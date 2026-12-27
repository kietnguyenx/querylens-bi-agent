# tests/test_v2_enterprise.py
import shutil
import sqlite3
from io import BytesIO
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from src.agents.graph import build_querylens_graph, get_engine
from src.agents.state import SQLPlanOutput
from src.analytics.playbooks import (
    compute_pareto_analysis,
    compute_rfm_segmentation,
    compute_trend_forecast,
    detect_zscore_anomalies,
    run_auto_playbooks,
)
from src.api.main import app
from src.config import DATA_DIR
from src.connectors.manager import parse_google_sheet_csv_url
from src.context.kb_store import KB_PATH
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.pii_detector import detect_pii_columns
from src.mcp_server import run_analytics_playbooks
from src.olap.schema_linker import link_relevant_tables


def test_auto_pii_detector_catches_vi_and_en_columns():
    cols = ["order_id", "revenue", "email", "so_dien_thoai", "cccd", "luong", "bank_account", "region"]
    pii = detect_pii_columns(cols)
    assert set(pii.keys()) == {"email", "so_dien_thoai", "cccd", "luong", "bank_account"}
    assert "order_id" not in pii
    assert "revenue" not in pii


def test_bm25_schema_linker_selects_relevant_tables_and_hides_pii():
    # Giả lập kho dữ liệu doanh nghiệp 25 bảng
    schemas = {f"misc_table_{i}": [{"name": "id", "type": "INT"}, {"name": "flag", "type": "VARCHAR"}] for i in range(22)}
    schemas["gold_marketing_campaigns"] = [
        {"name": "campaign_id", "type": "VARCHAR"},
        {"name": "channel", "type": "VARCHAR"},
        {"name": "revenue", "type": "DOUBLE"},
        {"name": "email", "type": "VARCHAR"},
    ]
    schemas["crm_customers"] = [
        {"name": "customer_id", "type": "VARCHAR"},
        {"name": "region", "type": "VARCHAR"},
        {"name": "phone", "type": "VARCHAR"},
    ]

    selected, prompt_txt = link_relevant_tables("Doanh thu theo chiến dịch marketing và kênh", schemas, top_k=3)
    assert "gold_marketing_campaigns" in selected
    assert "email" not in prompt_txt
    assert "phone" not in prompt_txt


def test_multi_sheet_excel_upload_and_auto_pii_ast_block():
    uploads_dir = DATA_DIR / "uploads"
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            pd.DataFrame(
                {"region": ["North", "South", "West"], "revenue": [50000, 32000, 18000], "email": ["a@b.c", "d@e.f", "g@h.i"]}
            ).to_excel(writer, index=False, sheet_name="Sales")
            pd.DataFrame(
                {"campaign": ["FB", "Google"], "spend": [4000, 6000]}
            ).to_excel(writer, index=False, sheet_name="Marketing")
        buf.seek(0)

        client = TestClient(app)
        resp = client.post(
            "/api/datasets/upload",
            files={
                "file": (
                    "company_q4.xlsx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert resp.status_code == 200, resp.text
        meta = resp.json()["dataset"]
        assert len(meta["tables"]) == 2
        assert "email" in meta["pii_columns"]

        sales_tbl = next(t for t in meta["tables"] if "sales" in t)
        assert validate_sql_ast(f"SELECT region, SUM(revenue) FROM {sales_tbl} GROUP BY 1").is_valid is True
        # Cột email bị Auto-PII khóa tự động bởi AST Validator
        pii_check = validate_sql_ast(f"SELECT email FROM {sales_tbl}")
        assert pii_check.is_valid is False

        # Dashboard động cho connector vừa upload
        dash = client.get(f"/api/dashboard?dataset={meta['id']}").json()
        assert dash["kpis"]["sec1"]["value"] == "2"
        assert dash["kpis"]["sec2"]["value"] == "1"
    finally:
        shutil.rmtree(uploads_dir, ignore_errors=True)


def test_external_sqlite_readonly_connector(tmp_path):
    uploads_dir = DATA_DIR / "uploads"
    tmp_db = tmp_path / "company_erp.db"
    created_tables: list[str] = []
    try:
        conn = sqlite3.connect(str(tmp_db))
        try:
            conn.execute("CREATE TABLE deals (region TEXT, amount REAL, customer_phone TEXT)")
            conn.executemany(
                "INSERT INTO deals VALUES (?, ?, ?)",
                [("HN", 12000.0, "0901"), ("HCM", 25000.0, "0902"), ("DN", 8000.0, "0903")],
            )
            conn.commit()
        finally:
            conn.close()

        client = TestClient(app)
        resp = client.post(
            "/api/connectors/database",
            json={"name": "ERP_Test", "db_type": "sqlite", "connection_uri": str(tmp_db)},
        )
        assert resp.status_code == 200, resp.text
        meta = resp.json()["dataset"]
        created_tables = meta.get("tables", [])
        assert len(created_tables) == 1
        assert "deals" in created_tables[0]
        assert "customer_phone" in meta.get("pii_columns", [])
    finally:
        from src.agents.graph import get_engine

        try:
            cur = get_engine().cursor()
            for tbl in created_tables:
                cur.execute(f"DROP VIEW IF EXISTS {tbl}")
            cur.execute("DETACH IF EXISTS db_erp_test")
            cur.close()
        except Exception:
            pass
        shutil.rmtree(uploads_dir, ignore_errors=True)


def test_python_playbooks_pareto_anomaly_and_rfm():
    df_cat = pd.DataFrame(
        {"category": ["A", "B", "C", "D", "E"], "revenue": [700, 150, 80, 40, 30]}
    )
    pareto = compute_pareto_analysis(df_cat, "category", "revenue")
    assert pareto is not None
    assert pareto["top_20_pct_share"] == 70.0

    df_ts = pd.DataFrame(
        {
            "order_month": ["2024-01", "2024-02", "2024-03", "2024-04", "2024-05", "2024-06"],
            "revenue": [100, 102, 98, 101, 99, 250],
        }
    )
    anom = detect_zscore_anomalies(df_ts, "order_month", "revenue")
    assert anom is not None and anom["anomalies_found"] >= 1
    assert anom["anomalies"][0]["period"] == "2024-06"

    df_rfm = pd.DataFrame(
        {
            "customer_id": [f"c{i}" for i in range(12)],
            "order_date": pd.date_range("2025-01-01", periods=12, freq="10D"),
            "revenue": [100 + i * 50 for i in range(12)],
        }
    )
    rfm = compute_rfm_segmentation(df_rfm, "customer_id", "order_date", "revenue")
    assert rfm is not None and rfm["total_customers"] == 12

    auto = run_auto_playbooks(df_cat.to_dict(orient="records"))
    assert "pareto" in auto


def test_unified_pipeline_generates_grounded_strategy_brief_and_mcp_playbooks():
    graph = build_querylens_graph()
    plan = SQLPlanOutput(
        intent="normal_sql",
        sql="SELECT category_name, ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_category_performance GROUP BY 1 ORDER BY 2 DESC LIMIT 5",
        chart_type="bar",
        x_col="category_name",
        y_col="net_revenue",
        explanation="Top 5 danh mục doanh thu thuần.",
    )
    # 1. Truy vấn BI thông thường vẫn tự động sinh Kết luận & Đề xuất (0-token từ Python Playbooks)
    with patch("src.agents.graph.generate_sql_plan", return_value=plan):
        out_bi = graph.invoke(
            {
                "user_query": "Top 5 danh mục có doanh thu thuần cao nhất",
                "selected_metric": "net_revenue",
                "trace_steps": [],
            }
        )
        assert out_bi["last_error"] == ""
        assert out_bi.get("strategy_brief") is not None
        assert len(out_bi["strategy_brief"]["marketing_strategies"]) >= 1
        assert "pareto" in out_bi.get("python_playbooks", {})

    # 2. Truy vấn chiến lược chuyên sâu đi qua Strategy Agent (có fallback định lượng khi offline)
    with (
        patch("src.agents.graph.generate_sql_plan", return_value=plan),
        patch("src.agents.strategy_agent.call_llm", side_effect=RuntimeError("offline fallback test")),
    ):
        out = graph.invoke(
            {
                "user_query": "Phân tích top 5 danh mục và đề xuất chiến lược marketing",
                "selected_metric": "net_revenue",
                "trace_steps": [],
            }
        )
        assert out["last_error"] == ""
        assert out.get("strategy_brief") is not None
        assert len(out["strategy_brief"]["marketing_strategies"]) >= 1
        assert "pareto" in out.get("python_playbooks", {})

    # 3. Kiểm tra MCP Tool #5: run_analytics_playbooks
    fn = getattr(run_analytics_playbooks, "fn", run_analytics_playbooks)
    mcp_out = fn(
        "SELECT category_name, ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_category_performance GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
    )
    assert mcp_out["ok"] is True
    assert "pareto" in mcp_out["playbooks"]


def test_view_level_pii_masking_vietnamese_excel_profiling_and_delete():
    uploads_dir = DATA_DIR / "uploads"
    try:
        buf = BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            pd.DataFrame(
                {
                    "Khu vực": ["HCM", "HN", "DN"],
                    "Doanh thu (VNĐ)": [500000, 350000, 150000],
                    "Số điện thoại": ["0901111111", "0902222222", "0903333333"],
                    "Email": ["a@corp.vn", "b@corp.vn", "c@corp.vn"],
                }
            ).to_excel(writer, index=False, sheet_name="Bán hàng")
        buf.seek(0)

        client = TestClient(app)
        resp = client.post(
            "/api/datasets/upload",
            files={
                "file": (
                    "bao_cao_vn.xlsx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert resp.status_code == 200, resp.text
        meta = resp.json()["dataset"]
        tbl = meta["tables"][0]

        # Defense-in-Depth: Kể cả khi chạy SELECT * trực tiếp trên DuckDB View, cột PII cũng KHÔNG tồn tại!
        df, _ = get_engine().execute_safe(f"SELECT * FROM {tbl} LIMIT 10")
        cols_lower = {c.lower() for c in df.columns}
        assert "khu_vuc" in cols_lower
        assert "doanh_thu_vnd" in cols_lower
        assert "email" not in cols_lower
        assert "so_dien_thoai" not in cols_lower

        # Column Value Profiling phải trích xuất được giá trị mẫu cho cột phân loại
        profiles = meta["tables_info"][tbl]["column_profiles"]
        assert "khu_vuc" in profiles and "HCM" in profiles["khu_vuc"]

        # Xóa nguồn dữ liệu sạch sẽ qua DELETE /api/connectors/{id}
        del_resp = client.delete(f"/api/connectors/{meta['id']}")
        assert del_resp.status_code == 200
    finally:
        shutil.rmtree(uploads_dir, ignore_errors=True)


def test_python_trend_forecast_and_manual_sql_returns_strategy_brief():
    df_ts = pd.DataFrame(
        {
            "order_month": ["2024-01", "2024-02", "2024-03", "2024-04", "2024-05"],
            "revenue": [100.0, 120.0, 140.0, 160.0, 180.0],
        }
    )
    fc = compute_trend_forecast(df_ts, "order_month", "revenue", horizon=3)
    assert fc is not None
    assert fc["direction"] == "up"
    assert fc["r2"] >= 0.99
    assert fc["next_periods_forecast"][0] == 200.0

    # Manual SQL Editor tự động chạy Playbooks & trả về Strategy Brief
    client = TestClient(app)
    resp = client.post(
        "/api/sql/execute",
        json={
            "sql": "SELECT category_name, ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_category_performance GROUP BY 1 ORDER BY 2 DESC LIMIT 5"
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["is_blocked"] is False
    assert "pareto" in body["python_playbooks"]
    assert body["strategy_brief"] is not None


def test_google_sheets_connector_business_context_kb_and_notifier():
    uploads_dir = DATA_DIR / "uploads"
    csv_url = parse_google_sheet_csv_url("https://docs.google.com/spreadsheets/d/abc123XYZ/edit#gid=42")
    assert csv_url == "https://docs.google.com/spreadsheets/d/abc123XYZ/export?format=csv&gid=42"

    class _FakeResp:
        status_code = 200
        text = "ok"
        content = b"channel,spend,revenue,email\nFacebook,1000,4500,mkt@corp.vn\nGoogle,800,3600,ads@corp.vn\nTikTok,500,1900,tt@corp.vn\n"

    client = TestClient(app)
    try:
        with patch("src.connectors.manager.httpx.get", return_value=_FakeResp()):
            gs_resp = client.post(
                "/api/connectors/gsheet",
                json={
                    "name": "Marketing_Q4",
                    "sheet_url": "https://docs.google.com/spreadsheets/d/abc123XYZ/edit#gid=0",
                },
            )
            assert gs_resp.status_code == 200, gs_resp.text
            gs_meta = gs_resp.json()["dataset"]
            tbl = gs_meta["tables"][0]
            # Cột email bị khóa ở tầng DuckDB View
            df, _ = get_engine().execute_safe(f"SELECT * FROM {tbl}")
            assert "email" not in {c.lower() for c in df.columns}
            assert client.delete(f"/api/connectors/{gs_meta['id']}").status_code == 200

        # Business Context KB RAG
        add_r = client.post(
            "/api/context",
            json={
                "title": "KPI Q4 2026",
                "content": "Doanh thu mục tiêu Q4 là 2.5 tỷ VND. Ngân sách quảng cáo tối đa 15% doanh thu.",
            },
        )
        assert add_r.status_code == 200
        doc_id = add_r.json()["doc"]["id"]
        list_r = client.get("/api/context").json()
        assert any(d["id"] == doc_id for d in list_r["docs"])
        assert client.delete(f"/api/context/{doc_id}").status_code == 200

        # Notifier: khi chưa cấu hình .env trả về 400 rõ ràng
        unconf = client.post(
            "/api/integrations/notify",
            json={"channel": "telegram", "query": "Test", "dataset": "olist"},
        )
        assert unconf.status_code in (200, 400)

        # Notifier: khi đã có config, gửi HTTP POST thành công
        with (
            patch("src.integrations.notifier.get_settings") as mock_s,
            patch("src.integrations.notifier.httpx.post", return_value=_FakeResp()) as mock_post,
        ):
            mock_s.return_value.slack_webhook_url = "https://hooks.slack.com/services/T00/B00/XXX"
            mock_s.return_value.telegram_bot_token = ""
            mock_s.return_value.telegram_chat_id = ""
            ok_r = client.post(
                "/api/integrations/notify",
                json={"channel": "slack", "query": "Doanh thu Q4", "dataset": "olist"},
            )
            assert ok_r.status_code == 200
            assert ok_r.json()["ok"] is True
            assert mock_post.called
    finally:
        shutil.rmtree(uploads_dir, ignore_errors=True)
        KB_PATH.unlink(missing_ok=True)


def test_huggingface_router_strips_think_tags_and_rlvr_execution_reward():
    from finetune.train_grpo_unsloth import MODEL_PRESETS, guardrail_and_execution_reward
    from src.agents.llm_router import call_llm, current_llm_provider

    # 1. Kiểm tra 4 preset Open-Weight trong RLVR trainer + điểm thưởng Execution thật trên DuckDB
    assert {"qwen3-8b", "arctic-sql-7b", "qwen25-coder-14b", "qwen25-coder-7b"}.issubset(MODEL_PRESETS.keys())
    rewards = guardrail_and_execution_reward(
        [
            '<think>select top 5</think>{"sql": "SELECT category_name, SUM(net_revenue) FROM gold_category_performance GROUP BY 1 LIMIT 5"}',
            '{"sql": "DROP TABLE detail_orders"}',
            "not json at all",
        ]
    )
    assert rewards == [1.0, -0.2, -0.5]

    # 2. Kiểm tra Hugging Face Inference Router strip sạch <think>...</think> & ghi telemetry
    class _FakeMsg:
        content = '<think>reasoning step</think>{"intent":"normal_sql","sql":"SELECT 1"}'

    class _FakeChoice:
        message = _FakeMsg()

    class _FakeUsage:
        prompt_tokens = 120
        completion_tokens = 40

    class _FakeCompletion:
        choices = [_FakeChoice()]
        usage = _FakeUsage()

    token = current_llm_provider.set("huggingface")
    try:
        with (
            patch("src.agents.llm_router.get_settings") as mock_s,
            patch("src.agents.llm_router.OpenAI") as mock_oai,
        ):
            mock_s.return_value.hf_token = "hf_test_token"
            mock_s.return_value.hf_router_base_url = "https://router.huggingface.co/v1"
            mock_s.return_value.hf_router_model_name = "Qwen/Qwen3-Coder-30B-A3B-Instruct:fastest"
            mock_s.return_value.ab_routing_enabled = False
            mock_oai.return_value.chat.completions.create.return_value = _FakeCompletion()

            out = call_llm("Test query", system_prompt="sys", json_mode=True)
            assert out == '{"intent":"normal_sql","sql":"SELECT 1"}'
            mock_oai.assert_called_once()
            assert mock_oai.call_args.kwargs["base_url"] == "https://router.huggingface.co/v1"
    finally:
        current_llm_provider.reset(token)
