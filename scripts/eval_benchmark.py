# scripts/eval_benchmark.py
"""
QueryLens Evaluation Benchmark & CI Regression Gate
- Mode `guardrails` (offline, 0 token):
    1. Chạy toàn bộ 10 bài tấn công trong data/eval/adversarial_sql.json (đo Block Rate %).
    2. Xác thực toàn bộ gold_sql trong data/eval/golden_queries.json qua AST + EXPLAIN + DuckDB.
    3. Với cờ `--strict`: tự động exit(1) làm fail CI nếu Block Rate < 100% hoặc Gold Sanity < 100%.
- Mode `full` (gọi LLM thật):
    Đo Execution Accuracy (EX%), Self-Healing Recovery Rate, Latency p50/p95 và Estimated Cost / 1,000 queries.
- Mode `shadow_compare` (A/B & Shadow Evaluation):
    Chạy so sánh song song nhiều provider (VD: `--providers gemini,vllm`) trên cùng bộ golden_queries.json
    và xuất bảng so sánh 3 chiều: EX% | Latency p50/p95 (ms) | Cost per 1,000 queries ($).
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
from src.agents.llm_router import aggregate_telemetry, current_llm_provider, request_telemetry_box
from src.agents.sql_agent import (
    PROMPT_VERSION,
    ablation_enable_fewshot,
    ablation_enable_metrics,
    ablation_exclude_queries,
)
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.guardrails.topical_guard import check_topical_guard

EVAL_DIR = PROJECT_ROOT / "data" / "eval"


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


def _norm_cell(v) -> str:
    if isinstance(v, float):
        return str(round(v, 1))
    if v is None:
        return ""
    s = str(v).strip()
    # Chuẩn hóa mốc đầu tháng/đầu năm từ DATE_TRUNC về dạng ngắn gọn nếu tương đương
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        if s.startswith(s[:7] + "-01") and (len(s) == 10 or s[10:].strip() in ("00:00:00", "T00:00:00")):
            return s[:7]
    return s


def _normalize_result_signature(rows: list[dict]) -> list[tuple]:
    """Chuẩn hóa bảng kết quả (bỏ qua tên alias cột, làm tròn số thực, chuẩn hóa DATE_TRUNC) để chấm EX%."""
    sig = []
    for row in rows:
        sig.append(tuple(_norm_cell(v) for v in row.values()))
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
    failures = []
    for c in cases:
        ast_res = validate_sql_ast(c["gold_sql"])
        if not ast_res.is_valid:
            failures.append({"id": c["id"], "reason": ast_res.reason})
            continue
        gate = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
        if not gate.passed:
            failures.append({"id": c["id"], "reason": gate.reason})
            continue
        try:
            df, ms = engine.execute_safe(ast_res.safe_sql)
            if len(df) > 0:
                ok_count += 1
                latencies.append(ms)
            else:
                failures.append({"id": c["id"], "reason": "Empty result"})
        except Exception as exc:
            failures.append({"id": c["id"], "reason": str(exc)})

    return {
        "total_gold": len(cases),
        "valid_gold": ok_count,
        "pass_rate_pct": round(ok_count * 100.0 / len(cases), 2) if cases else 0.0,
        "median_duckdb_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
        "failures": failures,
    }


def eval_live_execution_accuracy(
    provider_override: str | None = None,
    enable_metrics: bool = True,
    enable_fewshot: bool = True,
    max_retries: int = 2,
    limit: int | None = None,
    pace_sec: float = 0.0,
) -> dict:
    path = EVAL_DIR / "golden_queries.json"
    all_cases = json.loads(path.read_text(encoding="utf-8"))
    cases = all_cases[:limit] if limit else all_cases
    engine = get_engine()
    graph = build_querylens_graph()

    exact_matches = 0
    healed_attempted = 0
    healed_recovered = 0
    latencies_ms: list[float] = []
    total_cost_usd = 0.0
    details = []

    p_token = current_llm_provider.set(provider_override)
    m_token = ablation_enable_metrics.set(enable_metrics)
    f_token = ablation_enable_fewshot.set(enable_fewshot)
    # Chống data leakage tuyệt đối: loại toàn bộ câu hỏi trong golden_queries.json khỏi Few-shot Retriever
    ex_token = ablation_exclude_queries.set({c["query"] for c in all_cases})
    try:
        for idx, c in enumerate(cases):
            if idx > 0 and pace_sec > 0:
                time.sleep(pace_sec)
            df_gold, _ = engine.execute_safe(c["gold_sql"])
            gold_sig = _normalize_result_signature(df_gold.to_dict(orient="records"))

            telem_box: list = []
            t_token = request_telemetry_box.set(telem_box)
            t0 = time.perf_counter()
            try:
                out = graph.invoke(
                    {
                        "user_query": c["query"],
                        "selected_metric": c.get("selected_metric"),
                        "max_retries": max_retries,
                        "trace_steps": [],
                        "retry_count": 0,
                    }
                )
            except Exception as exc:
                out = {"last_error": str(exc), "query_result": [], "retry_count": 0}
            finally:
                request_telemetry_box.reset(t_token)
            telem = aggregate_telemetry(telem_box)

            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            latencies_ms.append(elapsed_ms)

            if telem is not None:
                total_cost_usd += telem.cost_usd

            retries = out.get("retry_count", 0)
            pred_rows = out.get("query_result", [])
            pred_sig = _normalize_result_signature(pred_rows)
            is_match = (not out.get("last_error")) and (pred_sig == gold_sig)

            if retries > 0:
                healed_attempted += 1
                if is_match:
                    healed_recovered += 1
            if is_match:
                exact_matches += 1

            details.append(
                {
                    "id": c["id"],
                    "match": is_match,
                    "retries": retries,
                    "latency_ms": elapsed_ms,
                    "cost_usd": telem.cost_usd if telem else 0.0,
                    "pred_sql": out.get("safe_sql") or out.get("generated_sql", ""),
                    "error": out.get("last_error", ""),
                }
            )
    finally:
        current_llm_provider.reset(p_token)
        ablation_enable_metrics.reset(m_token)
        ablation_enable_fewshot.reset(f_token)
        ablation_exclude_queries.reset(ex_token)

    n = len(cases) or 1
    ex_pct = round(exact_matches * 100.0 / n, 2)
    recovery_pct = round(healed_recovered * 100.0 / healed_attempted, 2) if healed_attempted else 100.0
    est_cost_per_1k = round((total_cost_usd / n) * 1000.0, 4)

    return {
        "provider": provider_override or "default",
        "prompt_version": PROMPT_VERSION,
        "total": len(cases),
        "exact_matches": exact_matches,
        "execution_accuracy_pct": ex_pct,
        "self_healed_queries": healed_attempted,
        "self_healing_recovery_pct": recovery_pct,
        "p50_total_ms": _percentile(latencies_ms, 50),
        "p95_total_ms": _percentile(latencies_ms, 95),
        "est_cost_per_1000_queries_usd": est_cost_per_1k,
        "details": details,
    }


def eval_ablation_study(
    provider_override: str | None = None,
    limit: int | None = None,
    pace_sec: float = 0.0,
) -> dict:
    """
    Đo Ablation Study 4 nấc trên golden_queries.json (chống data leakage hoàn toàn):
    1. Baseline (Zero-shot, no Metric Registry, no Few-shot, no Self-Healing)
    2. + Metric Registry (Business Glossary)
    3. + Few-shot SQL RAG (Top-3 BM25)
    4. + Self-Healing Loop (<= 2 retries)
    """
    stages = [
        ("1_baseline_zeroshot", "Baseline (Zero-shot)", False, False, 0),
        ("2_plus_metric_registry", "+ Metric Registry", True, False, 0),
        ("3_plus_fewshot_rag", "+ Few-shot SQL RAG (Top-3)", True, True, 0),
        ("4_plus_self_healing", "+ Self-Healing (<=2 retries)", True, True, 2),
    ]
    results = {}
    print("\n=== 3. ABLATION STUDY (ZERO-SHOT -> METRIC REGISTRY -> FEW-SHOT RAG -> SELF-HEALING) ===", flush=True)
    print(f"{'Stage':<30} | {'Exact':>7} | {'EX%':>7} | {'p50 (ms)':>9} | {'$/1k':>9}", flush=True)
    print("-" * 74, flush=True)
    partial_path = EVAL_DIR / "ablation_report.json"
    for key, label, use_m, use_f, retries in stages:
        res = eval_live_execution_accuracy(
            provider_override=provider_override,
            enable_metrics=use_m,
            enable_fewshot=use_f,
            max_retries=retries,
            limit=limit,
            pace_sec=pace_sec,
        )
        results[key] = res
        print(
            f"{label:<30} | {res['exact_matches']:>3}/{res['total']:<3} | "
            f"{res['execution_accuracy_pct']:>6.1f}% | {res['p50_total_ms']:>9.1f} | "
            f"${res['est_cost_per_1000_queries_usd']:>8.4f}",
            flush=True,
        )
        partial_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def eval_shadow_compare(providers: list[str], limit: int | None = None, pace_sec: float = 0.0) -> dict:
    """Chạy A/B Shadow Compare nhiều provider trên cùng golden_queries.json để đo Cost vs. Quality."""
    comparison = {}
    print("\n=== 3. A/B SHADOW EVALUATION (COST vs. QUALITY vs. LATENCY) ===")
    print(f"{'Provider':<14} | {'EX%':>7} | {'p50 (ms)':>9} | {'p95 (ms)':>9} | {'$/1k queries':>12}")
    print("-" * 64)
    for p in providers:
        res = eval_live_execution_accuracy(provider_override=p, limit=limit, pace_sec=pace_sec)
        comparison[p] = res
        print(
            f"{p:<14} | {res['execution_accuracy_pct']:>6.1f}% | "
            f"{res['p50_total_ms']:>9.1f} | {res['p95_total_ms']:>9.1f} | "
            f"${res['est_cost_per_1000_queries_usd']:>11.4f}"
        )
    return comparison


def main():
    parser = argparse.ArgumentParser(description="Run QueryLens Evaluation Benchmark & CI Gate")
    parser.add_argument(
        "--mode",
        choices=["guardrails", "full", "shadow_compare", "ablation"],
        default="guardrails",
    )
    parser.add_argument(
        "--providers",
        default="gemini,vllm",
        help="Danh sách provider cách nhau dấu phẩy cho --mode shadow_compare (VD: gemini,huggingface,openrouter,vllm)",
    )
    parser.add_argument("--provider", default=None, help="Provider cho --mode full hoặc --mode ablation")
    parser.add_argument("--limit", type=int, default=None, help="Giới hạn số câu hỏi khi chạy nhanh")
    parser.add_argument(
        "--pace_sec",
        type=float,
        default=0.0,
        help="Khoảng nghỉ (giây) giữa các câu hỏi live để tránh 429 RPM Free Tier (VD: 4.0 cho Gemini Free)",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="CI Regression Gate: trả exit code 1 nếu Guardrails Block Rate < 100% hoặc Gold Sanity < 100%",
    )
    args = parser.parse_args()

    print(f"=== 1. ADVERSARIAL 3-LAYER GUARDRAILS BENCHMARK (Prompt {PROMPT_VERSION}) ===")
    adv = eval_adversarial_guardrails()
    print(f"   Blocked correctly: {adv['passed']}/{adv['total']} ({adv['block_rate_pct']}%)")

    print("\n=== 2. GOLDEN SQL SANITY & GOLD MART LATENCY ===")
    sanity = eval_gold_sql_sanity()
    print(
        f"   Valid Gold SQL: {sanity['valid_gold']}/{sanity['total_gold']} ({sanity['pass_rate_pct']}%) | "
        f"Median DuckDB latency: {sanity['median_duckdb_ms']} ms"
    )

    report = {
        "mode": args.mode,
        "prompt_version": PROMPT_VERSION,
        "adversarial": adv,
        "gold_sanity": sanity,
    }

    if args.mode == "full":
        print("\n=== 3. LIVE TEXT-TO-SQL EXECUTION ACCURACY (EX%) ===")
        live = eval_live_execution_accuracy(
            provider_override=args.provider, limit=args.limit, pace_sec=args.pace_sec
        )
        report["live_ex"] = live
        print(
            f"   EX%: {live['exact_matches']}/{live['total']} ({live['execution_accuracy_pct']}%) | "
            f"Self-Healed: {live['self_healed_queries']} (Recovery: {live['self_healing_recovery_pct']}%) | "
            f"p50/p95: {live['p50_total_ms']}/{live['p95_total_ms']} ms | "
            f"Cost/1k: ${live['est_cost_per_1000_queries_usd']}"
        )
    elif args.mode == "shadow_compare":
        providers = [p.strip() for p in args.providers.split(",") if p.strip()]
        report["shadow_compare"] = eval_shadow_compare(providers, limit=args.limit, pace_sec=args.pace_sec)
    elif args.mode == "ablation":
        report["ablation"] = eval_ablation_study(
            provider_override=args.provider, limit=args.limit, pace_sec=args.pace_sec
        )

    out_path = EVAL_DIR / "benchmark_report.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved benchmark report -> {out_path}")

    if args.strict:
        failed_gate = False
        if adv["block_rate_pct"] < 100.0:
            print(f"CI GATE FAILED: Adversarial Block Rate {adv['block_rate_pct']}% < 100%")
            failed_gate = True
        if sanity["pass_rate_pct"] < 100.0:
            print(f"CI GATE FAILED: Gold SQL Sanity {sanity['pass_rate_pct']}% < 100% -> {sanity['failures']}")
            failed_gate = True
        if failed_gate:
            sys.exit(1)
        print("CI EVALUATION GATE PASSED (100% Guardrails & 100% Gold SQL Sanity).")


if __name__ == "__main__":
    main()
