# src/mcp_server.py
"""
QueryLens MCP Server (Model Context Protocol — FastMCP).
Đóng gói toàn bộ lớp truy cập dữ liệu DuckDB OLAP, Metric Registry và 3-Layer Guardrails
thành MCP Server độc lập để bất kỳ MCP Client (Claude Desktop, Cursor, LangGraph MCP Adapter)
đều có thể kết nối và truy vấn an toàn.

Chạy độc lập:
    python -m src.mcp_server
"""
import math
from typing import Any

from fastmcp import FastMCP

from src.agents.graph import get_engine
from src.config import load_schema_policy
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.olap.driver_analysis import compute_driver_breakdown
from src.olap.metric_registry import resolve_metrics

mcp = FastMCP(
    name="QueryLens-OLAP-MCP",
    instructions=(
        "Guardrailed DuckDB OLAP & Semantic Metric Registry server. "
        "Always inspect schema via list_tables_and_schema and resolve KPI formulas via resolve_kpi_metric "
        "before calling run_safe_olap_query."
    ),
)


@mcp.tool()
def list_tables_and_schema() -> dict[str, Any]:
    """Trả về danh sách bảng được phép truy vấn (allowlist từ schema_policy.yaml) kèm schema DuckDB."""
    policy = load_schema_policy()
    allowed = policy["security"]["allowed_tables"]
    forbidden_cols = set(c.lower() for c in policy["security"].get("forbidden_columns", []))

    engine = get_engine()
    cur = engine.cursor()
    schemas: dict[str, list[dict[str, str]]] = {}
    try:
        existing_views = {r[0].lower() for r in cur.execute("SHOW TABLES").fetchall()}
        for table in allowed:
            if table.lower() not in existing_views:
                continue
            cols = cur.execute(f"DESCRIBE {table}").fetchall()
            schemas[table] = [
                {"column": r[0], "type": r[1]}
                for r in cols
                if r[0].lower() not in forbidden_cols
            ]
    finally:
        cur.close()

    return {
        "dialect": policy.get("dialect", "duckdb"),
        "allowed_tables_loaded": list(schemas.keys()),
        "schemas": schemas,
    }


@mcp.tool()
def resolve_kpi_metric(query: str, selected_metric: str | None = None) -> dict[str, Any]:
    """Tra cứu định nghĩa công thức KPI chuẩn từ metrics_registry.yaml và phát hiện KPI mơ hồ (HITL)."""
    res = resolve_metrics(query, selected_metric)
    return {
        "is_ambiguous": res.is_ambiguous,
        "clarification_question": res.clarification_question,
        "options": res.options or [],
        "matched_metrics": res.matched_metrics,
    }


def _sanitize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chuẩn hóa NaN/Inf/date/Timestamp thành JSON thuần tương thích mọi MCP Client."""
    cleaned = []
    for row in rows:
        item = {}
        for k, v in row.items():
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                item[k] = None
            elif hasattr(v, "isoformat"):
                item[k] = v.isoformat()
            else:
                item[k] = v
        cleaned.append(item)
    return cleaned


@mcp.tool()
def run_safe_olap_query(sql: str) -> dict[str, Any]:
    """
    Thực thi truy vấn SQL đọc-chỉ qua đầy đủ 2 lớp bảo vệ:
    sqlglot AST Validator -> DuckDB EXPLAIN Cost-Gate -> DuckDBEngine.execute_safe().
    """
    ast_res = validate_sql_ast(sql)
    if not ast_res.is_valid:
        return {"ok": False, "stage": "ast_validator", "error": ast_res.reason, "rows": []}

    engine = get_engine()
    gate = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
    if not gate.passed:
        return {
            "ok": False,
            "stage": "explain_cost_gate",
            "error": gate.reason,
            "estimated_rows": gate.estimated_rows,
            "rows": [],
        }

    try:
        df, latency_ms = engine.execute_safe(ast_res.safe_sql)
        return {
            "ok": True,
            "safe_sql": ast_res.safe_sql,
            "referenced_tables": ast_res.referenced_tables,
            "estimated_rows": gate.estimated_rows,
            "latency_ms": latency_ms,
            "row_count": len(df),
            "rows": _sanitize_rows(df.to_dict(orient="records")),
        }
    except Exception as exc:
        return {"ok": False, "stage": "duckdb_execute", "error": str(exc), "rows": []}


@mcp.tool()
def run_driver_breakdown(
    dim_col: str = "category_name",
    metric_col: str = "net_revenue",
    top_n: int = 5,
) -> dict[str, Any]:
    """
    Tính toán đóng góp biến động MoM (%) chính xác bằng Python trên 2 tháng gần nhất
    của bảng gold_category_performance (không để LLM tự nhẩm số).
    """
    if dim_col != "category_name" or metric_col not in ("net_revenue", "gross_revenue", "total_orders"):
        return {
            "ok": False,
            "error": "Chỉ hỗ trợ dim_col='category_name' và metric_col trong ('net_revenue', 'gross_revenue', 'total_orders').",
        }

    engine = get_engine()
    months_df, _ = engine.execute_safe(
        "SELECT order_month, COUNT(*) AS cnt FROM gold_category_performance "
        "GROUP BY 1 HAVING COUNT(*) >= 10 ORDER BY 1 DESC LIMIT 2"
    )
    if len(months_df) < 2:
        return {"ok": False, "error": "Chưa đủ 2 tháng dữ liệu để tính Driver Analysis."}

    cur_m = str(months_df.iloc[0]["order_month"])[:10]
    prev_m = str(months_df.iloc[1]["order_month"])[:10]
    df_cur, _ = engine.execute_safe(
        f"SELECT {dim_col}, {metric_col} FROM gold_category_performance WHERE order_month = DATE '{cur_m}'"
    )
    df_prev, _ = engine.execute_safe(
        f"SELECT {dim_col}, {metric_col} FROM gold_category_performance WHERE order_month = DATE '{prev_m}'"
    )

    breakdown = compute_driver_breakdown(
        df_current=df_cur,
        df_previous=df_prev,
        dim_col=dim_col,
        metric_col=metric_col,
        top_n=max(1, min(20, int(top_n))),
    )
    return {
        "ok": True,
        "previous_month": prev_m[:7],
        "current_month": cur_m[:7],
        **breakdown,
    }


@mcp.tool()
def run_analytics_playbooks(sql: str) -> dict[str, Any]:
    """
    Thực thi truy vấn an toàn qua AST + EXPLAIN + DuckDB rồi chạy tự động
    các Python Analytical Playbooks (Pareto 80/20, Z-Score Anomaly Detection, RFM Segmentation).
    """
    from src.analytics.playbooks import run_auto_playbooks

    query_res = run_safe_olap_query.fn(sql) if hasattr(run_safe_olap_query, "fn") else run_safe_olap_query(sql)
    if not query_res.get("ok"):
        return query_res
    playbooks = run_auto_playbooks(query_res.get("rows", []))
    return {
        "ok": True,
        "row_count": query_res["row_count"],
        "latency_ms": query_res["latency_ms"],
        "playbooks": playbooks,
    }


if __name__ == "__main__":
    mcp.run()
