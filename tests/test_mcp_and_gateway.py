# tests/test_mcp_and_gateway.py
from unittest.mock import patch

from src.agents.llm_router import choose_ab_provider, estimate_cost_usd
from src.mcp_server import (
    list_tables_and_schema,
    resolve_kpi_metric,
    run_driver_breakdown,
    run_safe_olap_query,
)
from src.observability.tracing import build_langfuse_callback, is_langfuse_enabled


def _call_mcp_tool(tool_obj, *args, **kwargs):
    """Tương thích cả FastMCP v2 (FunctionTool.fn) và v3 (hàm Python thuần)."""
    fn = getattr(tool_obj, "fn", tool_obj)
    return fn(*args, **kwargs)


def test_mcp_list_tables_and_schema_excludes_pii():
    res = _call_mcp_tool(list_tables_and_schema)
    assert res["dialect"] == "duckdb"
    assert "gold_daily_sales" in res["allowed_tables_loaded"]
    for cols in res["schemas"].values():
        col_names = {c["column"].lower() for c in cols}
        assert "customer_unique_id" not in col_names


def test_mcp_resolve_kpi_metric_hitl():
    res = _call_mcp_tool(resolve_kpi_metric, "Cho tôi xem doanh thu tháng 10")
    assert res["is_ambiguous"] is True
    assert len(res["options"]) >= 2


def test_mcp_run_safe_olap_query_allows_select_and_blocks_drop():
    ok_res = _call_mcp_tool(
        run_safe_olap_query,
        "SELECT ROUND(SUM(net_revenue), 2) AS total_rev FROM gold_daily_sales",
    )
    assert ok_res["ok"] is True
    assert ok_res["row_count"] == 1
    assert "LIMIT" in ok_res["safe_sql"].upper()

    bad_res = _call_mcp_tool(run_safe_olap_query, "DROP TABLE gold_daily_sales")
    assert bad_res["ok"] is False
    assert bad_res["stage"] == "ast_validator"


def test_mcp_run_driver_breakdown():
    res = _call_mcp_tool(run_driver_breakdown, "category_name", "net_revenue", 3)
    assert res["ok"] is True
    assert len(res["top_drivers"]) > 0


def test_ab_router_and_cost_estimation():
    assert choose_ab_provider("vllm") == "vllm"
    assert choose_ab_provider("openrouter") == "openrouter"
    cost_gemini = estimate_cost_usd("gemini-3.5-flash-lite", 1000, 300)
    cost_local = estimate_cost_usd("vllm-local", 1000, 300)
    assert cost_gemini > cost_local > 0


def test_langfuse_graceful_noop_without_keys():
    with patch("src.observability.tracing.get_settings") as mock_s:
        mock_s.return_value.langfuse_public_key = ""
        mock_s.return_value.langfuse_secret_key = ""
        assert is_langfuse_enabled() is False
        assert build_langfuse_callback() is None


def test_telemetry_propagates_across_langgraph_and_aggregates():
    from src.agents.graph import build_querylens_graph
    from src.agents.llm_router import _record_telemetry, aggregate_telemetry, request_telemetry_box
    from src.agents.state import SQLPlanOutput

    def fake_gen(q, m):
        _record_telemetry(
            "gemini",
            "gemini-3.5-flash-lite",
            "Gemini 3.5 Flash-Lite",
            "gemini-3.5-flash-lite",
            q,
            "{}",
            500,
            120,
            320.0,
        )
        return SQLPlanOutput(
            intent="normal_sql",
            sql="SELECT COUNT(*) AS cnt FROM gold_daily_sales",
            chart_type="table",
            explanation="ok",
        )

    box = []
    tok = request_telemetry_box.set(box)
    try:
        with patch("src.agents.graph.generate_sql_plan", side_effect=fake_gen):
            g = build_querylens_graph()
            g.invoke({"user_query": "Tổng số dòng gold_daily_sales", "trace_steps": []})
    finally:
        request_telemetry_box.reset(tok)

    agg = aggregate_telemetry(box)
    assert agg is not None
    assert agg.input_tokens == 500
    assert agg.output_tokens == 120
    assert agg.cost_usd > 0


def test_ast_forbidden_function_message_and_manual_sql_endpoint():
    from fastapi.testclient import TestClient

    from src.api.main import app
    from src.guardrails.ast_validator import validate_sql_ast

    res = validate_sql_ast("SELECT * FROM read_parquet('/etc/passwd')")
    assert res.is_valid is False
    assert "read_parquet" in res.reason

    client = TestClient(app)
    ok = client.post(
        "/api/sql/execute",
        json={"sql": "SELECT ROUND(SUM(net_revenue), 2) AS rev FROM gold_daily_sales", "dataset": "olist"},
    ).json()
    assert ok["is_blocked"] is False
    assert len(ok["query_result"]) == 1

    blocked = client.post(
        "/api/sql/execute",
        json={"sql": "DELETE FROM gold_daily_sales", "dataset": "olist"},
    ).json()
    assert blocked["is_blocked"] is True


def test_sse_stream_and_query_cache_hit():
    from fastapi.testclient import TestClient

    from src.agents.state import SQLPlanOutput
    from src.api.main import app
    from src.api.services.query_cache import query_cache

    query_cache.clear()
    fake_plan = SQLPlanOutput(
        intent="normal_sql",
        sql="SELECT ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_daily_sales",
        chart_type="table",
        explanation="Cached test SQL.",
    )
    client = TestClient(app)
    with patch("src.agents.graph.generate_sql_plan", return_value=fake_plan) as mock_gen:
        # Lần 1: SSE stream chạy qua LangGraph và lưu cache
        r1 = client.post(
            "/api/query/stream",
            json={"query": "Tổng doanh thu thuần cache test", "selected_metric": "net_revenue", "dataset": "olist"},
        )
        assert r1.status_code == 200
        assert "event: step" in r1.text
        assert "event: result" in r1.text
        assert mock_gen.call_count == 1

        # Lần 2: Trả từ TTL Query Cache (0 LLM call mới)
        r2 = client.post(
            "/api/query",
            json={"query": "  Tổng   doanh thu thuần cache test  ", "selected_metric": "net_revenue", "dataset": "olist"},
        ).json()
        assert r2["cache_hit"] is True
        assert mock_gen.call_count == 1


def test_multi_turn_history_forwarded_to_sql_agent():
    from src.agents.graph import build_querylens_graph
    from src.agents.state import SQLPlanOutput

    captured = {}

    def spy_gen(q, m, history=None):
        captured["history"] = history
        return SQLPlanOutput(
            intent="normal_sql",
            sql="SELECT COUNT(*) AS cnt FROM gold_daily_sales",
            chart_type="table",
            explanation="ok",
        )

    g = build_querylens_graph()
    with patch("src.agents.graph.generate_sql_plan", side_effect=spy_gen):
        g.invoke(
            {
                "user_query": "Lọc riêng năm 2018",
                "conversation_history": [{"query": "Tổng đơn hàng", "sql": "SELECT SUM(total_orders) FROM gold_daily_sales"}],
                "trace_steps": [],
            }
        )
    assert len(captured.get("history") or []) == 1
    assert captured["history"][0]["query"] == "Tổng đơn hàng"

