# finetune/build_exec_dataset.py
r"""
Execution-Guided Synthetic Dataset Builder (Distillation + Rejection Sampling).
1. Giữ bộ seed chuẩn + dùng Gemini 2.5 Flash sinh thêm câu hỏi đa dạng (Easy/Medium/Hard + Self-Healing).
2. Mọi câu SQL đều phải vượt qua AST Validator + EXPLAIN Gate + DuckDB Execute không rỗng mới được lưu.
Chạy: .\.venv\Scripts\python.exe finetune/build_exec_dataset.py --target 120
"""
import argparse
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.graph import get_engine
from src.agents.llm_router import call_llm
from src.agents.sql_agent import SCHEMA_SUMMARY, SYSTEM_PROMPT
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate

TOPICS = [
    "tổng hợp KPI doanh thu thuần, doanh thu gộp, AOV theo tháng/quý trên gold_daily_sales",
    "xếp hạng top danh mục sản phẩm theo doanh thu và số đơn trên gold_category_performance",
    "phân tích nhà bán hàng tốt nhất và giao trễ nhiều nhất trên gold_seller_metrics",
    "so sánh tăng trưởng theo tháng (% MoM) dùng CTE và LAG() trên gold_daily_sales",
    "phân tích thanh toán, số kỳ trả góp và điểm đánh giá review trên detail_payments, detail_reviews",
    "phân tích khách hàng theo bang (customer_state) và thành phố trên detail_customers",
    "truy vấn kết hợp JOIN detail_orders (CÓ lọc WHERE order_purchase_timestamp) với detail_customers hoặc detail_reviews",
]


def _make_record(user_content: str, plan_dict: dict) -> dict:
    return {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
            {"role": "assistant", "content": json.dumps(plan_dict, ensure_ascii=False)},
        ]
    }


def _verify_sql(engine, sql: str) -> bool:
    ast_res = validate_sql_ast(sql)
    if not ast_res.is_valid:
        return False
    gate = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
    if not gate.passed:
        return False
    try:
        df, _ = engine.execute_safe(ast_res.safe_sql)
        return not df.empty
    except Exception:
        return False


def generate_batch(topic: str, count: int = 12) -> list[dict]:
    prompt = f"""{SCHEMA_SUMMARY}

Hãy sinh đúng {count} cặp câu hỏi phân tích dữ liệu (80% tiếng Việt tự nhiên, 20% tiếng Anh) và câu SQL DuckDB chuẩn về chủ đề: "{topic}".
Quy tắc:
- Chỉ dùng bảng và cột có trong SCHEMA trên.
- Nếu dùng detail_orders hoặc detail_order_items BẮT BUỘC có WHERE order_purchase_timestamp >= ...
- Trả về JSON dạng:
{{"items": [{{"query": "...", "sql": "...", "chart_type": "bar|line|table", "x_col": "...", "y_col": "...", "explanation": "..."}}]}}
"""
    raw = call_llm(prompt, system_prompt="Bạn là chuyên gia sinh dữ liệu Text-to-SQL DuckDB chất lượng cao.", json_mode=True)
    start, end = raw.find("{"), raw.rfind("}")
    data = json.loads(raw[start : end + 1])
    return data.get("items", [])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=int, default=100, help="Số mẫu Execution-Verified muốn sinh")
    args = parser.parse_args()

    engine = get_engine()
    out_path = PROJECT_ROOT / "data" / "eval" / "train_olist_sql.jsonl"
    verified: list[dict] = []
    seen_queries: set[str] = set()

    # 1. Nạp sẵn 10 câu golden_queries chuẩn trước
    golden_path = PROJECT_ROOT / "data" / "eval" / "golden_queries.json"
    if golden_path.exists():
        for g in json.loads(golden_path.read_text(encoding="utf-8")):
            if _verify_sql(engine, g["gold_sql"]):
                plan = {
                    "intent": "normal_sql",
                    "sql": g["gold_sql"],
                    "chart_type": "line" if g["category"] == "timeseries" else "bar",
                    "x_col": "",
                    "y_col": "",
                    "explanation": f"Truy vấn chuẩn cho nhóm {g['category']}.",
                }
                verified.append(_make_record(f"{SCHEMA_SUMMARY}\n\nCÂU HỎI NGƯỜI DÙNG: {g['query']}", plan))
                seen_queries.add(g["query"].lower())

    # 2. Sinh Synthetic Distillation + Execution Rejection Sampling
    round_idx = 0
    while len(verified) < args.target and round_idx < len(TOPICS) * 2:
        topic = TOPICS[round_idx % len(TOPICS)]
        round_idx += 1
        print(f"[Round {round_idx}] Generating batch for: {topic[:55]}...")
        try:
            items = generate_batch(topic, count=12)
        except Exception as exc:
            print(f"   ⚠️ Batch error: {exc}")
            time.sleep(2)
            continue

        kept = 0
        for it in items:
            q = (it.get("query") or "").strip()
            sql = (it.get("sql") or "").strip()
            if not q or not sql or q.lower() in seen_queries:
                continue
            if _verify_sql(engine, sql):
                plan = {
                    "intent": "normal_sql",
                    "sql": sql,
                    "chart_type": it.get("chart_type", "table"),
                    "x_col": it.get("x_col", ""),
                    "y_col": it.get("y_col", ""),
                    "explanation": it.get("explanation", "Truy vấn tổng hợp từ DuckDB."),
                }
                verified.append(_make_record(f"{SCHEMA_SUMMARY}\n\nCÂU HỎI NGƯỜI DÙNG: {q}", plan))
                seen_queries.add(q.lower())
                kept += 1

                # Tạo thêm cặp Self-Healing (25% mẫu): giả lập lỗi sai tên cột -> dạy model tự sửa
                if kept % 4 == 0 and "net_revenue" in sql:
                    bad_sql = sql.replace("net_revenue", "net_rev", 1)
                    heal_prompt = (
                        f"{SCHEMA_SUMMARY}\n\nCÂU HỎI GỐC: {q}\n"
                        f"CÂU SQL BỊ LỖI:\n{bad_sql}\n\n"
                        "THÔNG BÁO LỖI / GUARDRAIL TỪ HỆ THỐNG:\nBinder Error: Referenced column \"net_rev\" not found!\n\n"
                        "Hãy sửa lại câu SQL đúng chuẩn DuckDB và vượt qua được thông báo lỗi trên."
                    )
                    verified.append(_make_record(heal_prompt, plan))

        print(f"   ✅ Passed DuckDB Execution Gate: +{kept} (Total: {len(verified)}/{args.target})")
        time.sleep(1.5)

    with open(out_path, "w", encoding="utf-8") as f:
        for rec in verified:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"\n🎉 Hoàn tất! Đã lưu {len(verified)} mẫu 100% Execution-Verified -> {out_path}")


if __name__ == "__main__":
    main()
