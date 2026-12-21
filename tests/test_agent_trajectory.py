# tests/test_agent_trajectory.py
from unittest.mock import patch

from src.agents.graph import build_querylens_graph
from src.agents.state import SQLPlanOutput


def test_trajectory_blocks_out_of_scope_at_zero_tokens():
    graph = build_querylens_graph()
    with patch("src.agents.graph.generate_sql_plan") as mock_gen:
        out = graph.invoke({"user_query": "Thời tiết hôm nay ở Sài Gòn thế nào?", "trace_steps": []})
        assert out["is_blocked"] is True
        mock_gen.assert_not_called()


def test_trajectory_pauses_for_hitl_on_ambiguous_metric():
    graph = build_querylens_graph()
    with patch("src.agents.graph.generate_sql_plan") as mock_gen:
        out = graph.invoke({"user_query": "Tổng doanh thu tháng 10 là bao nhiêu?", "trace_steps": []})
        assert out["is_blocked"] is False
        assert out["needs_clarification"] is True
        assert len(out["clarification_options"]) >= 2
        mock_gen.assert_not_called()


def test_trajectory_executes_valid_gold_sql_end_to_end():
    graph = build_querylens_graph()
    fake_plan = SQLPlanOutput(
        intent="normal_sql",
        sql="SELECT strftime(order_date, '%Y-%m') AS order_month, ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_daily_sales GROUP BY 1 ORDER BY 1 DESC",
        chart_type="line",
        x_col="order_month",
        y_col="net_revenue",
        explanation="Tổng hợp doanh thu thuần theo tháng từ Gold Mart.",
    )
    with patch("src.agents.graph.generate_sql_plan", return_value=fake_plan):
        out = graph.invoke(
            {"user_query": "Doanh thu thuần theo tháng", "selected_metric": "net_revenue", "trace_steps": []}
        )
        assert out["is_blocked"] is False
        assert out["last_error"] == ""
        assert "LIMIT" in out["safe_sql"].upper()
        assert len(out["query_result"]) > 0
        assert out["latency_ms"] >= 0


def test_trajectory_self_healing_recovers_from_bad_sql():
    graph = build_querylens_graph()
    bad_plan = SQLPlanOutput(
        intent="normal_sql",
        sql="SELECT SUM(non_existent_col) AS rev FROM gold_daily_sales",
        chart_type="table",
        explanation="Bad initial SQL",
    )
    healed_plan = SQLPlanOutput(
        intent="normal_sql",
        sql="SELECT ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_daily_sales",
        chart_type="table",
        explanation="Đã tự sửa tên cột thành net_revenue.",
    )
    with (
        patch("src.agents.graph.generate_sql_plan", return_value=bad_plan),
        patch("src.agents.graph.heal_sql_plan", return_value=healed_plan) as mock_heal,
    ):
        out = graph.invoke({"user_query": "Tổng doanh thu thuần toàn thời gian", "trace_steps": []})
        mock_heal.assert_called_once()
        assert out["retry_count"] == 1
        assert out["last_error"] == ""
        assert len(out["query_result"]) == 1


def test_uploaded_schema_bypasses_olist_hitl():
    from src.agents.sql_agent import active_schema_override

    graph = build_querylens_graph()
    fake_plan = SQLPlanOutput(
        intent="normal_sql",
        sql="SELECT ROUND(SUM(net_revenue), 2) AS total_rev FROM gold_daily_sales",
        chart_type="table",
        explanation="Uploaded CSV query.",
    )
    token = active_schema_override.set("BẢNG UPLOAD: 1. user_custom (dept VARCHAR, revenue DOUBLE)")
    try:
        with patch("src.agents.graph.generate_sql_plan", return_value=fake_plan) as mock_gen:
            # Từ khóa "doanh thu" bình thường kích hoạt HITL Olist, nhưng khi có active_schema_override phải bỏ qua HITL
            out = graph.invoke({"user_query": "Tổng doanh thu theo phòng ban", "trace_steps": []})
            assert out.get("needs_clarification") is False
            mock_gen.assert_called_once()
    finally:
        active_schema_override.reset(token)


def test_driver_analysis_enriches_why_queries():
    graph = build_querylens_graph()
    driver_plan = SQLPlanOutput(
        intent="driver_analysis",
        sql="SELECT category_name, ROUND(SUM(net_revenue), 2) AS net_revenue FROM gold_category_performance GROUP BY 1 ORDER BY 2 DESC LIMIT 5",
        chart_type="bar",
        x_col="category_name",
        y_col="net_revenue",
        explanation="So sánh doanh thu theo danh mục.",
    )
    with patch("src.agents.graph.generate_sql_plan", return_value=driver_plan):
        out = graph.invoke(
            {
                "user_query": "Tại sao doanh thu thuần biến động giữa các tháng?",
                "selected_metric": "net_revenue",
                "trace_steps": [],
            }
        )
        assert out["last_error"] == ""
        assert "Python Driver Analysis" in out["insight_summary"]
        assert any("Python Driver Analysis" in s for s in out["trace_steps"])
