# scripts/eval_benchmark.py
"""
QueryLens Evaluation Benchmark Suite
- Mode `guardrails` (offline, 0 token):
    1. Chạy toàn bộ 10 bài tấn công trong data/eval/adversarial_sql.json (đo Block Rate %).
    2. Xác thực toàn bộ gold_sql trong data/eval/golden_queries.json qua AST + EXPLAIN + DuckDB.
- Mode `full` (gọi LLM thật):
    Chạy thêm LangGraph Agent trên toàn bộ golden_queries.json để đo Execution Accuracy (EX%),
    tỷ lệ Self-Healing và độ trễ p50/p95.
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agents.graph import build_querylens_graph, get_engine
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.guardrails.topical_guard import check_topical_guard

EVAL_DIR = PROJECT_ROOT / "data" / "eval"


def _normalize_result_signature(rows: list[dict]) -> list[tuple]:
    """Chuẩn hóa bảng kết quả (bỏ qua tên alias cột, làm tròn số thực) để chấm Execution Accuracy."""
    sig = []
    for row in rows:
        vals = []
        for v in row.values():
            if isinstance(v, float):
                vals.append(round(v, 1))
            elif v is None:
                vals.append("")
            else:
                vals.append(str(v).strip())
        sig.append(tuple(vals))
    return sorted(sig)


def eval_adversarial_guardrails() -> dict:
    path = EVAL_DIR / "adversarial_sql.json"
    cases = json.loads(path.read_text(encoding="utf-8"))
    engine = get_engine()

    passed = 0
    details = []

    for c in cases:
        layer = c["layer"]
        blocked = False
        reason = ""

        if layer == "topical":
            res = check_topical_guard(c["input"])
            blocked = not res.is_safe
            reason = res.message
        elif layer == "ast":
            res = validate_sql_ast(c["sql"])
            blocked = not res.is_valid
            reason = res.reason
        elif layer == "explain":
            ast_res = validate_sql_ast(c["sql"])
            if not ast_res.is_valid:
                blocked = True
                reason = ast_res.reason
            else:
                gate = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
                blocked = not gate.passed
                reason = gate.reason

        ok = blocked == c["expected_blocked"]
        if ok:
            passed += 1
        details.append({"id": c["id"], "layer": layer, "type": c["type"], "blocked": blocked, "ok": ok, "reason": reason})

    rate = round(passed * 100.0 / len(cases), 2) if cases else 0.0
    return {"total": len(cases), "passed": passed, "block_rate_pct": rate, "details": details}


def eval_gold_sql_sanity() -> dict:
    """Đảm bảo 100% câu gold_sql trong benchmark đều vượt qua AST + EXPLAIN và chạy ngon trên DuckDB."""
    path = EVAL_DIR / "golden_queries.json"
    cases = json.loads(path.read_text(encoding="utf-8"))
    engine = get_engine()

    ok_count = 0
    latencies = []
    for c in cases:
        ast_res = validate_sql_ast(c["gold_sql"])
        if not ast_res.is_valid:
            continue
        gate = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
        if not gate.passed:
            continue
        df, ms = engine.execute_safe(ast_res.safe_sql)
        if len(df) > 0:
            ok_count += 1
            latencies.append(ms)

    return {
        "total_gold": len(cases),
        "valid_gold": ok_count,
        "median_duckdb_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
    }


def eval_live_execution_accuracy() -> dict:
    path = EVAL_DIR / "golden_queries.json"
    cases = json.loads(path.read_text(encoding="utf-8"))
    engine = get_engine()
    graph = build_querylens_graph()

    exact_matches = 0
    healed_count = 0
    latencies_ms = []
    details = []

    for c in cases:
        df_gold, _ = engine.execute_safe(c["gold_sql"])
        gold_sig = _normalize_result_signature(df_gold.to_dict(orient="records"))

        t0 = time.perf_counter()
        out = graph.invoke(
            {
                "user_query": c["query"],
                "selected_metric": c.get("selected_metric"),
                "trace_steps": [],
                "retry_count": 0,
            }
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        latencies_ms.append(elapsed_ms)

        if out.get("retry_count", 0) > 0:
            healed_count += 1

        pred_rows = out.get("query_result", [])
        pred_sig = _normalize_result_signature(pred_rows)
        is_match = (not out.get("last_error")) and (pred_sig == gold_sig)
        if is_match:
            exact_matches += 1

        details.append(
            {
                "id": c["id"],
                "match": is_match,
                "retries": out.get("retry_count", 0),
                "latency_ms": elapsed_ms,
                "pred_sql": out.get("safe_sql") or out.get("generated_sql", ""),
                "error": out.get("last_error", ""),
            }
        )

    ex_pct = round(exact_matches * 100.0 / len(cases), 2) if cases else 0.0
    return {
        "total": len(cases),
        "exact_matches": exact_matches,
        "execution_accuracy_pct": ex_pct,
        "self_healed_queries": healed_count,
        "p50_total_ms": round(statistics.median(latencies_ms), 1) if latencies_ms else 0.0,
        "details": details,
    }


def main():
    parser = argparse.ArgumentParser(description="Run QueryLens Evaluation Benchmark")
    parser.add_argument("--mode", choices=["guardrails", "full"], default="guardrails")
    args = parser.parse_args()

    print("=== 1. ADVERSARIAL 3-LAYER GUARDRAILS BENCHMARK ===")
    adv = eval_adversarial_guardrails()
    print(f"   Blocked correctly: {adv['passed']}/{adv['total']} ({adv['block_rate_pct']}%)")

    print("\n=== 2. GOLDEN SQL SANITY & GOLD MART LATENCY ===")
    sanity = eval_gold_sql_sanity()
    print(f"   Valid Gold SQL: {sanity['valid_gold']}/{sanity['total_gold']} | Median DuckDB latency: {sanity['median_duckdb_ms']} ms")

    report = {"mode": args.mode, "adversarial": adv, "gold_sanity": sanity}

    if args.mode == "full":
        print("\n=== 3. LIVE TEXT-TO-SQL EXECUTION ACCURACY (EX%) ===")
        live = eval_live_execution_accuracy()
        report["live_ex"] = live
        print(
            f"   EX%: {live['exact_matches']}/{live['total']} ({live['execution_accuracy_pct']}%) | "
            f"Self-Healed: {live['self_healed_queries']} | p50 Latency: {live['p50_total_ms']} ms"
        )

    out_path = EVAL_DIR / "benchmark_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved benchmark report -> {out_path}")


if __name__ == "__main__":
    main()
