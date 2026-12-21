# src/agents/sql_agent.py
from contextvars import ContextVar

from src.agents.llm_router import call_llm
from src.agents.state import SQLPlanOutput
from src.olap.metric_registry import format_metrics_for_prompt

# ContextVar cho phép thay đổi schema động khi người dùng truy vấn file CSV/Parquet vừa upload
active_schema_override: ContextVar[str | None] = ContextVar("active_schema_override", default=None)

# Phiên bản prompt để đối chiếu regression trong Langfuse & Benchmark Report
PROMPT_VERSION = "v1.3.0"

SCHEMA_SUMMARY = """
CÁC BẢNG DỮ LIỆU DUCKDB HIỆN CÓ (ƯU TIÊN DÙNG BẢNG GOLD KHI CÓ THỂ):
1. gold_daily_sales (order_date DATE, total_orders BIGINT, delivered_orders BIGINT, canceled_orders BIGINT, late_orders BIGINT, net_revenue DOUBLE, gross_revenue DOUBLE)
2. gold_category_performance (category_name VARCHAR, order_month DATE, total_orders BIGINT, net_revenue DOUBLE, gross_revenue DOUBLE)
3. gold_seller_metrics (seller_id VARCHAR, total_orders BIGINT, net_revenue DOUBLE, late_orders BIGINT)
4. detail_orders (order_id VARCHAR, customer_id VARCHAR, order_status VARCHAR, order_purchase_timestamp TIMESTAMP, order_delivered_customer_date TIMESTAMP, order_estimated_delivery_date TIMESTAMP)
5. detail_order_items (order_id VARCHAR, order_item_id INT, product_id VARCHAR, seller_id VARCHAR, price DOUBLE, freight_value DOUBLE, order_purchase_timestamp TIMESTAMP)
6. detail_products (product_id VARCHAR, category_name VARCHAR, product_weight_g DOUBLE)
7. detail_customers (customer_id VARCHAR, customer_city VARCHAR, customer_state VARCHAR)
8. detail_payments (order_id VARCHAR, payment_type VARCHAR, payment_installments INT, payment_value DOUBLE)
9. detail_reviews (review_id VARCHAR, order_id VARCHAR, review_score INT)
"""

SYSTEM_PROMPT = """Bạn là Senior Data Analyst viết SQL chuẩn DuckDB.
Quy tắc BẮT BUỘC:
1. Chỉ viết duy nhất 1 câu SELECT hợp lệ.
2. Ưu tiên dùng bảng gold_* nếu trả lời được câu hỏi; nếu dùng bảng detail_orders hoặc detail_order_items thì BẮT BUỘC có WHERE theo order_purchase_timestamp.
3. Nếu câu hỏi hỏi nguyên nhân biến động ("tại sao", "nguyên nhân", "kéo giảm", "why"), đặt intent="driver_analysis"; ngược lại đặt intent="normal_sql".
4. Trả về đúng định dạng JSON theo schema:
{"intent": "normal_sql|driver_analysis", "sql": "...", "chart_type": "bar|line|table", "x_col": "...", "y_col": "...", "explanation": "..."}"""


def _parse_plan(raw_json: str) -> SQLPlanOutput:
    raw = raw_json.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        raw = raw[start : end + 1]
    return SQLPlanOutput.model_validate_json(raw)


def _format_history(history: list[dict[str, str]] | None) -> str:
    if not history:
        return ""
    recent = history[-3:]
    lines = ["NGỮ CẢNH CÁC LƯỢT HỎI TRƯỚC (DÙNG KHI NGƯỜI DÙNG HỎI ĐÀO SÂU / LỌC TIẾP):"]
    for idx, turn in enumerate(recent, 1):
        q = (turn.get("query") or "").strip()
        sql = (turn.get("sql") or "").strip()
        if q:
            lines.append(f"- Lượt {idx}: \"{q}\"")
            if sql:
                lines.append(f"  SQL đã chạy: {sql}")
    return "\n".join(lines) + "\n\n"


def generate_sql_plan(
    user_query: str,
    matched_metrics: list[dict],
    conversation_history: list[dict[str, str]] | None = None,
) -> SQLPlanOutput:
    schema_ctx = active_schema_override.get() or SCHEMA_SUMMARY
    metrics_ctx = format_metrics_for_prompt(matched_metrics)
    hist_ctx = _format_history(conversation_history)
    prompt = f"{schema_ctx}\n\n{metrics_ctx}\n\n{hist_ctx}CÂU HỎI NGƯỜI DÙNG: {user_query}"
    raw = call_llm(prompt, system_prompt=SYSTEM_PROMPT, json_mode=True)
    return _parse_plan(raw)


def heal_sql_plan(user_query: str, bad_sql: str, error_msg: str) -> SQLPlanOutput:
    schema_ctx = active_schema_override.get() or SCHEMA_SUMMARY
    prompt = (
        f"{schema_ctx}\n\n"
        f"CÂU HỎI GỐC: {user_query}\n"
        f"CÂU SQL BỊ LỖI:\n{bad_sql}\n\n"
        f"THÔNG BÁO LỖI / GUARDRAIL TỪ HỆ THỐNG:\n{error_msg}\n\n"
        "Hãy sửa lại câu SQL đúng chuẩn DuckDB và vượt qua được thông báo lỗi trên."
    )
    raw = call_llm(prompt, system_prompt=SYSTEM_PROMPT, json_mode=True)
    return _parse_plan(raw)
