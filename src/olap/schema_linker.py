# src/olap/schema_linker.py
"""
Structured Schema RAG / BM25 Schema Linker.
Khi doanh nghiệp kết nối kho dữ liệu có hàng chục đến hàng trăm bảng, Schema Linker tự động
chấm điểm BM25 + độ khớp tên cột/bảng để chỉ chọn Top-K bảng liên quan nhất đưa vào Prompt LLM,
đồng thời tự động ẩn mọi cột PII đã bị phát hiện.
"""
import math
import re
from typing import Any

from src.guardrails.pii_detector import detect_pii_columns

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_\u00C0-\u1EF9]+")

# Từ điển ánh xạ đồng nghĩa Việt -> Anh giúp BM25 bắt chính xác bảng tiếng Anh từ câu hỏi tiếng Việt
_VI_EN_HINTS: dict[str, list[str]] = {
    "doanh": ["revenue", "sales", "amount", "price", "gmv", "income"],
    "thu": ["revenue", "sales", "income"],
    "đơn": ["order", "orders", "sales", "invoice"],
    "hàng": ["order", "product", "item", "delivery", "shipping"],
    "khách": ["customer", "client", "user", "member", "account"],
    "sản": ["product", "item", "sku", "category"],
    "phẩm": ["product", "item", "category"],
    "danh": ["category", "catalog", "segment"],
    "mục": ["category", "segment"],
    "giao": ["delivery", "shipping", "late", "logistics"],
    "trễ": ["late", "delay", "delivery"],
    "hủy": ["cancel", "canceled", "churn"],
    "thanh": ["payment", "billing", "invoice"],
    "toán": ["payment", "billing"],
    "đánh": ["review", "rating", "score"],
    "giá": ["review", "price", "score"],
    "nhà": ["seller", "vendor", "supplier", "merchant"],
    "bán": ["seller", "sales", "merchant"],
    "tháng": ["month", "date", "daily", "monthly", "time"],
    "ngày": ["date", "daily", "timestamp", "time"],
    "vùng": ["state", "region", "city", "area"],
    "khu": ["region", "state", "city"],
    "nhân": ["employee", "staff", "hr"],
    "viên": ["employee", "staff"],
    "chiến": ["campaign", "marketing", "channel"],
    "dịch": ["campaign", "marketing"],
}


def _tokenize(text: str) -> list[str]:
    raw = [t.lower() for t in _TOKEN_RE.findall(text or "")]
    expanded: list[str] = []
    for tok in raw:
        expanded.append(tok)
        if "_" in tok:
            expanded.extend(p for p in tok.split("_") if p)
        if tok in _VI_EN_HINTS:
            expanded.extend(_VI_EN_HINTS[tok])
    return expanded


def profile_table_columns(
    conn: Any,
    table_name: str,
    columns: list[dict[str, str]],
    pii_columns: set[str] | None = None,
    max_samples: int = 4,
) -> dict[str, str]:
    """
    Column Value Profiling (nhẹ, <5ms/bảng):
    - Cột phân loại (VARCHAR, không phải PII): trích tối đa 4 giá trị mẫu để LLM viết WHERE chính xác.
    - Cột ngày/thời gian (DATE/TIMESTAMP): trích khoảng [min .. max].
    """
    forbidden = {c.lower() for c in (pii_columns or set())}
    profiles: dict[str, str] = {}
    cur = conn.cursor()
    try:
        for col in columns[:16]:
            cname = col.get("name", "")
            ctype = (col.get("type") or "").upper()
            if not cname or cname.lower() in forbidden:
                continue
            qcol = f'"{cname.replace(chr(34), "")}"'
            try:
                if "DATE" in ctype or "TIMESTAMP" in ctype:
                    row = cur.execute(f"SELECT MIN({qcol}), MAX({qcol}) FROM {table_name}").fetchone()
                    if row and row[0] is not None and row[1] is not None:
                        profiles[cname] = f"[{str(row[0])[:10]}..{str(row[1])[:10]}]"
                elif "VARCHAR" in ctype or "TEXT" in ctype or "STRING" in ctype:
                    rows = cur.execute(
                        f"SELECT {qcol} FROM {table_name} WHERE {qcol} IS NOT NULL "
                        f"GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT {max_samples}"
                    ).fetchall()
                    vals = [str(r[0])[:24] for r in rows if r[0] is not None and str(r[0]).strip()]
                    if vals and not all(len(v) > 20 for v in vals):
                        quoted = ", ".join(f"'{v}'" for v in vals)
                        profiles[cname] = f"[VD: {quoted}]"
            except Exception:
                continue
    finally:
        cur.close()
    return profiles


def link_relevant_tables(
    query: str,
    table_schemas: dict[str, list[dict[str, str]]],
    top_k: int = 6,
    extra_forbidden_cols: set[str] | None = None,
    column_profiles: dict[str, dict[str, str]] | None = None,
) -> tuple[list[str], str]:
    """
    Chọn Top-K bảng liên quan nhất bằng BM25 trên tên bảng + tên cột.
    Trả về (selected_table_names, formatted_schema_prompt_without_pii).
    """
    if not table_schemas:
        return [], "Không có bảng dữ liệu nào được kết nối."

    table_names = list(table_schemas.keys())
    docs: dict[str, list[str]] = {}
    for tname, cols in table_schemas.items():
        # Đưa tên bảng 2 lần để ưu tiên khớp tên bảng trực tiếp
        col_text = " ".join(c.get("name", "") for c in cols)
        docs[tname] = _tokenize(f"{tname} {tname} {col_text}")

    # Nếu tổng số bảng <= top_k, vẫn xếp hạng theo độ liên quan nhưng giữ đủ toàn bộ bảng
    q_tokens = _tokenize(query)
    n_docs = len(docs)
    avgdl = sum(len(d) for d in docs.values()) / max(1, n_docs)

    df: dict[str, int] = {}
    for toks in docs.values():
        for w in set(toks):
            df[w] = df.get(w, 0) + 1

    k1, b = 1.5, 0.75
    scored: list[tuple[float, str]] = []
    for tname in table_names:
        doc = docs[tname]
        dl = len(doc) or 1
        tf: dict[str, int] = {}
        for w in doc:
            tf[w] = tf.get(w, 0) + 1

        score = 0.0
        for qw in q_tokens:
            if qw not in tf:
                continue
            idf = math.log(1 + (n_docs - df.get(qw, 0) + 0.5) / (df.get(qw, 0) + 0.5))
            num = tf[qw] * (k1 + 1)
            den = tf[qw] + k1 * (1 - b + b * (dl / avgdl))
            score += idf * (num / den)

        # Ưu tiên nhẹ tầng gold_* nếu hòa điểm với detail_*
        if tname.lower().startswith("gold_"):
            score += 0.25
        scored.append((score, tname))

    scored.sort(key=lambda x: x[0], reverse=True)
    selected = [t for _, t in scored[: max(1, top_k)]]

    forbidden = {c.lower() for c in (extra_forbidden_cols or set())}
    lines = ["SCHEMA CÁC BẢNG LIÊN QUAN NHẤT (AUTO-LINKED, ĐÃ ẨN PII & KÈM GIÁ TRỊ MẪU):"]
    for idx, tname in enumerate(selected, 1):
        cols = table_schemas[tname]
        col_names = [c["name"] for c in cols]
        auto_pii = set(detect_pii_columns(col_names).keys()) | forbidden
        safe_cols = [c for c in cols if c["name"].lower() not in auto_pii]
        t_prof = (column_profiles or {}).get(tname, {})
        parts = []
        for c in safe_cols:
            hint = t_prof.get(c["name"])
            parts.append(f"{c['name']} {c['type']} {hint}" if hint else f"{c['name']} {c['type']}")
        lines.append(f"{idx}. {tname} ({', '.join(parts)})")

    return selected, "\n".join(lines)


def build_live_schema_map(conn: Any, allowed_tables: set[str]) -> dict[str, list[dict[str, str]]]:
    """Đọc schema thật trực tiếp từ DuckDB cho tập bảng được phép truy cập."""
    cur = conn.cursor()
    result: dict[str, list[dict[str, str]]] = {}
    try:
        views = {r[0].lower(): r[0] for r in cur.execute("SHOW TABLES").fetchall()}
        for t in sorted(allowed_tables):
            t_low = t.lower()
            real_name = views.get(t_low)
            if not real_name:
                continue
            rows = cur.execute(f"DESCRIBE {real_name}").fetchall()
            result[real_name] = [{"name": r[0], "type": r[1]} for r in rows]
    finally:
        cur.close()
    return result
