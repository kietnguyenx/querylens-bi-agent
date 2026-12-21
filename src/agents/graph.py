# src/agents/graph.py
import re

from langgraph.graph import END, StateGraph

from src.agents.sql_agent import active_schema_override, generate_sql_plan, heal_sql_plan
from src.agents.state import AgentState
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.guardrails.topical_guard import check_topical_guard
from src.olap.driver_analysis import compute_driver_breakdown
from src.olap.duckdb_engine import DuckDBEngine
from src.olap.metric_registry import resolve_metrics

_engine: DuckDBEngine | None = None
_DRIVER_QUERY_RE = re.compile(
    r"(?i)\b(tại\s*sao|nguyên\s*nhân|biến\s*động|kéo\s*giảm|kéo\s*tăng|driver|why)\b"
)


def get_engine() -> DuckDBEngine:
    global _engine
    if _engine is None:
        _engine = DuckDBEngine()
    return _engine


def node_topical_guard(state: AgentState) -> dict:
    res = check_topical_guard(state["user_query"])
    steps = list(state.get("trace_steps", []))
    if not res.is_safe:
        steps.append(f"🛡️ Topical Guardrail: Chặn ({res.category})")
        return {"is_blocked": True, "block_reason": res.message, "trace_steps": steps}
    steps.append("🛡️ Topical Guardrail: Hợp lệ (0-token)")
    return {"is_blocked": False, "trace_steps": steps}


def node_metric_resolver(state: AgentState) -> dict:
    steps = list(state.get("trace_steps", []))
    # Nếu người dùng đang truy vấn file CSV/Parquet tự kéo thả lên -> bỏ qua từ điển KPI cứng của Olist
    if active_schema_override.get():
        steps.append("📐 Metric Registry: Schema động (Uploaded Dataset) -> Bỏ qua KPI Olist cố định")
        return {
            "needs_clarification": False,
            "matched_metrics": [],
            "trace_steps": steps,
        }

    res = resolve_metrics(state["user_query"], state.get("selected_metric"))
    if res.is_ambiguous:
        steps.append("❓ Metric Registry: Phát hiện KPI mơ hồ -> Chờ HITL")
        return {
            "needs_clarification": True,
            "clarification_question": res.clarification_question,
            "clarification_options": res.options or [],
            "trace_steps": steps,
        }
    names = [m["key"] for m in res.matched_metrics]
    steps.append(f"📐 Metric Registry: Khớp {names if names else 'tự do'}")
    return {
        "needs_clarification": False,
        "matched_metrics": res.matched_metrics,
        "trace_steps": steps,
    }


def node_sql_generator(state: AgentState) -> dict:
    history = state.get("conversation_history") or []
    plan = (
        generate_sql_plan(state["user_query"], state.get("matched_metrics", []), history)
        if history
        else generate_sql_plan(state["user_query"], state.get("matched_metrics", []))
    )
    steps = list(state.get("trace_steps", []))
    ctx_note = f" • {len(history)} turn ctx" if history else ""
    steps.append(f"🧠 SQL Generator: Đã sinh câu truy vấn ({plan.intent} • {plan.chart_type}{ctx_note})")
    return {
        "intent": plan.intent,
        "generated_sql": plan.sql,
        "chart_config": {"type": plan.chart_type, "x": plan.x_col, "y": plan.y_col},
        "insight_summary": plan.explanation,
        "retry_count": 0,
        "last_error": "",
        "trace_steps": steps,
    }


def node_ast_and_explain(state: AgentState) -> dict:
    steps = list(state.get("trace_steps", []))
    ast_res = validate_sql_ast(state.get("generated_sql", ""))
    if not ast_res.is_valid:
        steps.append(f"🚫 AST Validator: {ast_res.reason}")
        return {"last_error": ast_res.reason, "trace_steps": steps}

    engine = get_engine()
    gate_res = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
    if not gate_res.passed:
        steps.append(f"⚡ EXPLAIN Cost-Gate: {gate_res.reason}")
        return {"last_error": gate_res.reason, "trace_steps": steps}

    steps.append(f"✅ AST + EXPLAIN Gate: An toàn (~{gate_res.estimated_rows:,} dòng)")
    return {
        "safe_sql": ast_res.safe_sql,
        "referenced_tables": ast_res.referenced_tables,
        "estimated_rows": gate_res.estimated_rows,
        "last_error": "",
        "trace_steps": steps,
    }


def _enrich_with_python_driver_analysis(
    engine: DuckDBEngine, base_summary: str
) -> tuple[str, str | None]:
    """
    Chạy tính toán đóng góp MoM hoàn toàn bằng Python (compute_driver_breakdown)
    trên 2 tháng đầy đủ gần nhất của gold_category_performance để không để LLM tự nhẩm số.
    """
    try:
        months_df, _ = engine.execute_safe(
            "SELECT order_month, COUNT(*) AS cnt FROM gold_category_performance "
            "GROUP BY 1 HAVING COUNT(*) >= 10 ORDER BY 1 DESC LIMIT 2"
        )
        if len(months_df) < 2:
            return base_summary, None
        cur_m = str(months_df.iloc[0]["order_month"])[:10]
        prev_m = str(months_df.iloc[1]["order_month"])[:10]

        df_cur, _ = engine.execute_safe(
            f"SELECT category_name, net_revenue FROM gold_category_performance WHERE order_month = DATE '{cur_m}'"
        )
        df_prev, _ = engine.execute_safe(
            f"SELECT category_name, net_revenue FROM gold_category_performance WHERE order_month = DATE '{prev_m}'"
        )
        breakdown = compute_driver_breakdown(
            df_current=df_cur,
            df_previous=df_prev,
            dim_col="category_name",
            metric_col="net_revenue",
            top_n=3,
        )
        top = breakdown.get("top_drivers", [])
        if not top:
            return base_summary, None

        driver_parts = [
            f"{d['category_name']} ({'+' if d['delta'] >= 0 else ''}{d['delta']:,.0f} • đóng góp {d['contribution_pct']}%)"
            for d in top
        ]
        sign = "+" if breakdown["pct_change"] >= 0 else ""
        addon = (
            f" [Python Driver Analysis {prev_m[:7]} → {cur_m[:7]}: "
            f"Biến động tổng {sign}{breakdown['pct_change']}% | Top tác động: {'; '.join(driver_parts)}]"
        )
        return (base_summary + addon).strip(), f"📊 Python Driver Analysis: Đã bóc tách đóng góp MoM ({prev_m[:7]} → {cur_m[:7]})"
    except Exception:
        return base_summary, None


def node_execute_duckdb(state: AgentState) -> dict:
    steps = list(state.get("trace_steps", []))
    engine = get_engine()
    try:
        df, latency_ms = engine.execute_safe(state["safe_sql"])
        steps.append(f"🦆 DuckDB Executor: {len(df)} dòng trong {latency_ms} ms")

        summary = state.get("insight_summary", "")
        should_run_driver = (not active_schema_override.get()) and (
            state.get("intent") == "driver_analysis"
            or bool(_DRIVER_QUERY_RE.search(state.get("user_query", "")))
        )
        if should_run_driver:
            summary, trace_note = _enrich_with_python_driver_analysis(engine, summary)
            if trace_note:
                steps.append(trace_note)

        return {
            "query_result": df.to_dict(orient="records"),
            "latency_ms": latency_ms,
            "insight_summary": summary,
            "last_error": "",
            "trace_steps": steps,
        }
    except Exception as e:
        steps.append(f"⚠️ DuckDB Error: {e}")
        return {"last_error": str(e), "trace_steps": steps}


def node_sql_healer(state: AgentState) -> dict:
    retries = state.get("retry_count", 0) + 1
    steps = list(state.get("trace_steps", []))
    steps.append(f"🔄 Self-Healing (Lần {retries}): Đang tự sửa SQL...")
    plan = heal_sql_plan(state["user_query"], state.get("generated_sql", ""), state.get("last_error", ""))
    return {
        "generated_sql": plan.sql,
        "retry_count": retries,
        "last_error": "",
        "trace_steps": steps,
    }


def build_querylens_graph():
    g = StateGraph(AgentState)
    g.add_node("topical_guard", node_topical_guard)
    g.add_node("metric_resolver", node_metric_resolver)
    g.add_node("sql_generator", node_sql_generator)
    g.add_node("ast_and_explain", node_ast_and_explain)
    g.add_node("execute_duckdb", node_execute_duckdb)
    g.add_node("sql_healer", node_sql_healer)

    g.set_entry_point("topical_guard")
    g.add_conditional_edges("topical_guard", lambda s: END if s.get("is_blocked") else "metric_resolver")
    g.add_conditional_edges("metric_resolver", lambda s: END if s.get("needs_clarification") else "sql_generator")
    g.add_edge("sql_generator", "ast_and_explain")
    g.add_conditional_edges(
        "ast_and_explain",
        lambda s: "sql_healer" if (s.get("last_error") and s.get("retry_count", 0) < 2) else (END if s.get("last_error") else "execute_duckdb"),
    )
    g.add_conditional_edges(
        "execute_duckdb",
        lambda s: "sql_healer" if (s.get("last_error") and s.get("retry_count", 0) < 2) else END,
    )
    g.add_edge("sql_healer", "ast_and_explain")
    return g.compile()
