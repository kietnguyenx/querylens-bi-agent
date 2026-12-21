# tests/test_ast_explain.py
import duckdb

from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate


def test_ast_allows_valid_select_and_adds_limit():
    res = validate_sql_ast("SELECT order_date, SUM(net_revenue) FROM gold_daily_sales GROUP BY 1")
    assert res.is_valid is True
    assert "LIMIT 100" in res.safe_sql.upper()
    assert "gold_daily_sales" in res.referenced_tables


def test_ast_blocks_destructive_and_unauthorized_sql():
    bad_queries = [
        "DROP TABLE gold_daily_sales",
        "DELETE FROM detail_orders WHERE 1=1",
        "SELECT * FROM gold_daily_sales; DROP TABLE detail_orders;",
        "SELECT * FROM information_schema.tables",
        "SELECT customer_unique_id FROM detail_customers",
        "SELECT * FROM read_csv('secrets.csv')",
    ]
    for sql in bad_queries:
        res = validate_sql_ast(sql)
        assert res.is_valid is False


def test_explain_gate_blocks_unfiltered_detail_table():
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE TABLE detail_orders (order_id VARCHAR, order_purchase_timestamp TIMESTAMP)")
    conn.execute("CREATE TABLE gold_daily_sales (order_date DATE, net_revenue DOUBLE)")

    # Bảng Detail không có WHERE theo ngày -> PHẢI CHẶN
    ast_detail = validate_sql_ast("SELECT COUNT(*) FROM detail_orders")
    gate_detail = check_explain_cost_gate(conn, ast_detail.safe_sql, ast_detail.referenced_tables)
    assert gate_detail.passed is False
    assert gate_detail.needs_rewrite is True

    # Bảng Detail CÓ lọc ngày -> CHO QUA
    ast_filtered = validate_sql_ast(
        "SELECT COUNT(*) FROM detail_orders WHERE order_purchase_timestamp >= '2018-01-01'"
    )
    gate_filtered = check_explain_cost_gate(conn, ast_filtered.safe_sql, ast_filtered.referenced_tables)
    assert gate_filtered.passed is True

    # Bảng Gold Marts -> CHO QUA NGAY
    ast_gold = validate_sql_ast("SELECT SUM(net_revenue) FROM gold_daily_sales")
    gate_gold = check_explain_cost_gate(conn, ast_gold.safe_sql, ast_gold.referenced_tables)
    assert gate_gold.passed is True


def test_ast_allows_valid_union_all_and_adds_limit():
    union_sql = (
        "SELECT 'delivered' AS metric, SUM(delivered_orders) AS val FROM gold_daily_sales "
        "UNION ALL "
        "SELECT 'canceled' AS metric, SUM(canceled_orders) AS val FROM gold_daily_sales"
    )
    res = validate_sql_ast(union_sql)
    assert res.is_valid is True
    assert "LIMIT 100" in res.safe_sql.upper()


def test_duckdb_engine_concurrent_thread_safety():
    from concurrent.futures import ThreadPoolExecutor

    from src.agents.graph import get_engine

    engine = get_engine()

    def _worker(idx: int) -> int:
        df, _ = engine.execute_safe(f"SELECT {idx} AS thread_id, COUNT(*) AS cnt FROM gold_daily_sales")
        return int(df.iloc[0]["thread_id"])

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(16)))
    assert sorted(results) == list(range(16))
