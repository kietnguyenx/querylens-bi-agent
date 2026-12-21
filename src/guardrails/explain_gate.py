# src/guardrails/explain_gate.py
import json
import re
from dataclasses import dataclass

import duckdb

from src.config import load_schema_policy


@dataclass
class ExplainGateResult:
    passed: bool
    estimated_rows: int
    reason: str
    needs_rewrite: bool = False


def _extract_max_cardinality(plan_node: dict | list) -> int:
    """Duyệt đệ quy cây JSON từ DuckDB EXPLAIN để lấy số dòng quét ước lượng lớn nhất."""
    max_rows = 0
    if isinstance(plan_node, list):
        for item in plan_node:
            max_rows = max(max_rows, _extract_max_cardinality(item))
    elif isinstance(plan_node, dict):
        for key in ("estimated_cardinality", "cardinality"):
            if key in plan_node:
                try:
                    max_rows = max(max_rows, int(plan_node[key]))
                except (TypeError, ValueError):
                    pass
        for v in plan_node.values():
            if isinstance(v, (dict, list)):
                max_rows = max(max_rows, _extract_max_cardinality(v))
    return max_rows


def check_explain_cost_gate(
    conn: duckdb.DuckDBPyConnection,
    safe_sql: str,
    referenced_tables: list[str],
) -> ExplainGateResult:
    """Lớp 3: Chặn Full-Table Scan trên bảng Detail lớn & kiểm tra ngưỡng dòng quét qua EXPLAIN."""
    policy = load_schema_policy()
    cg = policy["cost_gate"]

    protected_tables = {t.lower() for t in cg.get("require_date_filter_on_tables", [])}
    date_cols = [c.lower() for c in cg.get("date_columns", [])]
    max_allowed_rows = int(cg.get("max_estimated_rows", 2_000_000))

    # 1. Kiểm tra luật bắt buộc lọc thời gian nếu chạm vào bảng Detail lớn
    if any(t in protected_tables for t in referenced_tables):
        sql_lower = safe_sql.lower()
        has_where = bool(re.search(r"\bwhere\b", sql_lower))
        has_date_col = any(col in sql_lower for col in date_cols)
        if not (has_where and has_date_col):
            return ExplainGateResult(
                passed=False,
                estimated_rows=0,
                reason="⚡ EXPLAIN Cost-Gate: Truy vấn bảng chi tiết bắt buộc phải có bộ lọc thời gian (WHERE order_purchase_timestamp >= ...) hoặc chuyển sang bảng Gold Marts.",
                needs_rewrite=True,
            )

    # 2. Chạy EXPLAIN (FORMAT JSON) trên cursor riêng để đảm bảo Thread-Safe đa luồng
    cur = conn.cursor()
    try:
        rows = cur.execute(f"EXPLAIN (FORMAT JSON) {safe_sql}").fetchall()
        est_rows = 0
        for r in rows:
            for cell in r:
                if isinstance(cell, str) and cell.strip().startswith(("{", "[")):
                    est_rows = max(est_rows, _extract_max_cardinality(json.loads(cell)))
        if est_rows > max_allowed_rows:
            return ExplainGateResult(
                passed=False,
                estimated_rows=est_rows,
                reason=f"⚡ EXPLAIN Cost-Gate chặn: Ước lượng quét {est_rows:,} dòng (vượt ngưỡng {max_allowed_rows:,}).",
                needs_rewrite=True,
            )
        return ExplainGateResult(True, est_rows, "OK", False)
    except Exception as e:
        return ExplainGateResult(False, 0, f"Lỗi khi chạy EXPLAIN: {e}", False)
    finally:
        cur.close()
