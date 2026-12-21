# src/ui/exporter.py
from io import BytesIO
from typing import Any

import pandas as pd


def export_audit_excel(
    rows: list[dict[str, Any]],
    user_query: str,
    safe_sql: str,
    latency_ms: float,
    trace_steps: list[str],
) -> bytes:
    """Xuất file .xlsx gồm dữ liệu truy vấn + nhật ký kiểm định SQL Lineage."""
    output = BytesIO()
    df_data = (
        pd.DataFrame(rows)
        if rows
        else pd.DataFrame({"info": ["Không có dòng dữ liệu nào được trả về"]})
    )

    audit_rows = [
        {"Field": "Câu hỏi người dùng", "Value": user_query},
        {"Field": "Câu lệnh SQL đã kiểm định (AST + EXPLAIN)", "Value": safe_sql},
        {"Field": "Thời gian thực thi DuckDB (ms)", "Value": latency_ms},
        {"Field": "Số dòng trả về", "Value": len(rows)},
        {"Field": "Nhật ký 3-Layer Guardrails", "Value": " | ".join(trace_steps)},
    ]
    df_audit = pd.DataFrame(audit_rows)

    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df_data.to_excel(writer, index=False, sheet_name="Query_Data")
        df_audit.to_excel(writer, index=False, sheet_name="SQL_Audit_Lineage")

    output.seek(0)
    return output.getvalue()
