# src/agents/sql_agent.py
from contextvars import ContextVar

from src.agents.llm_router import call_llm
from src.agents.state import SQLPlanOutput
from src.olap.fewshot_retriever import retrieve_fewshot_examples
from src.olap.metric_registry import format_metrics_for_prompt

# ContextVar cho phép thay đổi schema động khi người dùng truy vấn file CSV/Parquet vừa upload
active_schema_override: ContextVar[str | None] = ContextVar("active_schema_override", default=None)
# ContextVar điều khiển bật/tắt thành phần để chạy Ablation Study sạch sẽ
# Mặc định tắt Few-shot RAG cho frontier model vì Ablation Study 40 câu chứng minh
# Metric Registry + Self-Healing đạt 39/40 (97.5% EX%), trong khi Top-3 Few-shot gây nhiễu cột (-12.5 pp, +23% cost).
ablation_enable_fewshot: ContextVar[bool] = ContextVar("ablation_enable_fewshot", default=False)
ablation_enable_metrics: ContextVar[bool] = ContextVar("ablation_enable_metrics", default=True)
ablation_exclude_queries: ContextVar[set[str] | None] = ContextVar("ablation_exclude_queries", default=None)

# Phiên bản prompt để đối chiếu regression trong Langfuse & Benchmark Report
PROMPT_VERSION = "v1.4.0"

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
1. Chỉ viết duy nhất 1 câu SELECT hợp lệ và chỉ SELECT đúng các cột câu hỏi yêu cầu.
2. Ưu tiên dùng bảng gold_* nếu trả lời được câu hỏi; lưu ý `gold_category_performance` là dữ liệu theo từng tháng nên khi tính tổng theo danh mục phải `GROUP BY category_name`. Nếu dùng `detail_orders` hoặc `detail_order_items` thì BẮT BUỘC có WHERE theo `order_purchase_timestamp`.
3. Khi nhóm theo tháng dùng `strftime(col, '%Y-%m')`, theo năm dùng `strftime(col, '%Y')`, làm tròn số thực bằng `ROUND(..., 2)`.
4. Nếu câu hỏi hỏi nguyên nhân biến động ("tại sao", "nguyên nhân", "kéo giảm", "why"), đặt intent="driver_analysis"; ngược lại đặt intent="normal_sql".
5. Trả về đúng định dạng JSON theo schema:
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
    enable_fewshot: bool | None = None,
    enable_metrics: bool | None = None,
) -> SQLPlanOutput:
    override_schema = active_schema_override.get()
    schema_ctx = override_schema or SCHEMA_SUMMARY

    use_metrics = ablation_enable_metrics.get() if enable_metrics is None else enable_metrics
    use_fewshot = ablation_enable_fewshot.get() if enable_fewshot is None else enable_fewshot

    metrics_ctx = format_metrics_for_prompt(matched_metrics) if use_metrics else ""
    # Chỉ bơm Few-shot Olist khi không dùng schema upload tùy chỉnh của công ty khác
    fewshot_ctx = (
        retrieve_fewshot_examples(
            user_query,
            top_k=3,
            exclude_queries=ablation_exclude_queries.get(),
        )
        if (use_fewshot and not override_schema)
        else ""
    )
    hist_ctx = _format_history(conversation_history)

    blocks = [b for b in (schema_ctx, metrics_ctx, fewshot_ctx, hist_ctx.strip()) if b]
    prompt = "\n\n".join(blocks) + f"\n\nCÂU HỎI NGƯỜI DÙNG: {user_query}"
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
