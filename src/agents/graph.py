# src/agents/graph.py
import re
import sqlite3
from pathlib import Path

from langgraph.graph import END, StateGraph

from src.agents.sql_agent import active_schema_override, generate_sql_plan, heal_sql_plan
from src.agents.state import AgentState
from src.agents.strategy_agent import generate_strategy_brief
from src.analytics.playbooks import run_auto_playbooks
from src.config import DATA_DIR
from src.db.connection import get_database_url, is_postgres_configured
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.guardrails.topical_guard import check_topical_guard
from src.integrations.market_search import search_market_context
from src.olap.driver_analysis import compute_driver_breakdown
from src.olap.duckdb_engine import DuckDBEngine
from src.olap.metric_registry import resolve_metrics

_engine: DuckDBEngine | None = None
_checkpoint_conn: sqlite3.Connection | None = None
_pg_checkpoint_pool = None
CHECKPOINT_DB_PATH = DATA_DIR / "langgraph_checkpoints.db"
_DRIVER_QUERY_RE = re.compile(
    r"(?i)\b(tại\s*sao|nguyên\s*nhân|biến\s*động|kéo\s*giảm|kéo\s*tăng|driver|why)\b"
)
_STRATEGY_QUERY_RE = re.compile(
    r"(?i)\b(chiến\s*lược|đề\s*xuất|marketing|giải\s*pháp|kế\s*hoạch|nên\s*làm\s*gì|tối\s*ưu|khuyến\s*nghị|strategy|recommend|action\s*plan|campaign|rfm)\b"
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
    # Ưu tiên conversation_history tường minh; nếu trống thì tự lấy từ LangGraph SqliteSaver turn_memory
    history = state.get("conversation_history") or state.get("turn_memory") or []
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
        "needs_cost_approval": False,
        "cost_approval_message": "",
        "trace_steps": steps,
    }


def node_ast_and_explain(state: AgentState) -> dict:
    steps = list(state.get("trace_steps", []))
    ast_res = validate_sql_ast(state.get("generated_sql", ""))
    if not ast_res.is_valid:
        steps.append(f"🚫 AST Validator: {ast_res.reason}")
        return {"last_error": ast_res.reason, "needs_cost_approval": False, "trace_steps": steps}

    engine = get_engine()
    gate_res = check_explain_cost_gate(
        engine.conn,
        ast_res.safe_sql,
        ast_res.referenced_tables,
        cost_approved=bool(state.get("cost_approved", False)),
    )
    if gate_res.needs_approval:
        steps.append(f"⚡ HITL Cost-Gate: Tạm dừng xin xác nhận (~{gate_res.estimated_rows:,} dòng)")
        return {
            "safe_sql": ast_res.safe_sql,
            "referenced_tables": ast_res.referenced_tables,
            "estimated_rows": gate_res.estimated_rows,
            "needs_cost_approval": True,
            "cost_approval_message": gate_res.reason,
            "last_error": "",
            "trace_steps": steps,
        }
    if not gate_res.passed:
        steps.append(f"⚡ EXPLAIN Cost-Gate: {gate_res.reason}")
        return {"last_error": gate_res.reason, "needs_cost_approval": False, "trace_steps": steps}

    steps.append(f"✅ AST + EXPLAIN Gate: An toàn (~{gate_res.estimated_rows:,} dòng)")
    return {
        "safe_sql": ast_res.safe_sql,
        "referenced_tables": ast_res.referenced_tables,
        "estimated_rows": gate_res.estimated_rows,
        "needs_cost_approval": False,
        "cost_approval_message": "",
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

        # Lưu vào turn_memory để LangGraph SqliteSaver tự giữ ngữ cảnh đa lượt theo thread_id
        prev_mem = list(state.get("turn_memory") or [])
        prev_mem.append({"query": state.get("user_query", ""), "sql": state.get("safe_sql", "")})

        return {
            "query_result": df.to_dict(orient="records"),
            "latency_ms": latency_ms,
            "insight_summary": summary,
            "last_error": "",
            "turn_memory": prev_mem[-3:],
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


def node_strategy_advisor(state: AgentState) -> dict:
    """
    Luồng thống nhất (DA/BA + Quản trị & Marketing):
    - Mọi truy vấn có dữ liệu đều tự động chạy Python Playbooks (Pareto/Z-Score/RFM)
      và xuất Kết luận + Phương án hành động trong cùng một báo cáo.
    - Gọi LLM Strategy Agent khi câu hỏi yêu cầu tư vấn chiến lược/đề xuất chuyên sâu;
      với truy vấn BI thông thường, tổng hợp nhanh 0-token trực tiếp từ số liệu Python.
    """
    rows = state.get("query_result") or []
    if not rows:
        return {}
    steps = list(state.get("trace_steps", []))
    playbooks = run_auto_playbooks(rows)
    if playbooks:
        pb_names = ", ".join(playbooks.keys())
        steps.append(f"📈 Python Playbooks: Đã tính toán định lượng ({pb_names})")

    market_ctx = None
    if state.get("enable_market_search"):
        market_ctx = search_market_context(
            user_query=state.get("user_query", ""),
            insight_summary=state.get("insight_summary", ""),
            playbooks=playbooks,
        )
        if market_ctx:
            src_cnt = len(market_ctx.get("sources") or [])
            steps.append(f"🌐 Market Grounding: Đã đối chiếu bối cảnh thị trường ({src_cnt} nguồn trích dẫn)")

    use_llm_strategy = bool(_STRATEGY_QUERY_RE.search(state.get("user_query", ""))) or bool(market_ctx)
    brief = generate_strategy_brief(
        user_query=state.get("user_query", ""),
        rows=rows,
        insight_summary=state.get("insight_summary", ""),
        playbooks=playbooks,
        use_llm=use_llm_strategy,
        market_context=market_ctx,
    )
    mode_tag = "LLM Strategy Agent" if use_llm_strategy else "Python Playbooks (0-token)"
    steps.append(
        f"🎯 Kết luận & Đề xuất ({mode_tag}): {len(brief.marketing_strategies)} phương án hành động"
    )
    return {
        "python_playbooks": playbooks,
        "strategy_brief": brief.model_dump(),
        "trace_steps": steps,
    }


def _create_sqlite_checkpointer(db_path: Path | str | None = None):
    """Khởi tạo Native LangGraph SqliteSaver bền vững theo thread_id (Offline / Local)."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    target = Path(db_path) if db_path else CHECKPOINT_DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    saver = SqliteSaver(conn)
    saver.setup()
    return saver, conn


def _create_postgres_checkpointer():
    """
    Khởi tạo Native LangGraph PostgresSaver trên Neon / Supabase.
    Đặt `prepare_threshold=None` và `row_factory=dict_row` để tương thích 100%
    với Neon Connection Pooler (`-pooler` PgBouncer) và Supabase Pooler.
    """
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        conninfo=get_database_url(),
        min_size=1,
        max_size=4,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
        open=True,
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return saver, pool


def build_querylens_graph(use_checkpointer: bool = False, db_path: Path | str | None = None):
    g = StateGraph(AgentState)
    g.add_node("topical_guard", node_topical_guard)
    g.add_node("metric_resolver", node_metric_resolver)
    g.add_node("sql_generator", node_sql_generator)
    g.add_node("ast_and_explain", node_ast_and_explain)
    g.add_node("execute_duckdb", node_execute_duckdb)
    g.add_node("sql_healer", node_sql_healer)
    g.add_node("strategy_advisor", node_strategy_advisor)

    def _route_after_ast(s: AgentState) -> str:
        if s.get("needs_cost_approval"):
            return END
        max_r = int(s.get("max_retries", 2))
        if s.get("last_error") and s.get("retry_count", 0) < max_r:
            return "sql_healer"
        if s.get("last_error"):
            return END
        return "execute_duckdb"

    def _route_after_exec(s: AgentState) -> str:
        max_r = int(s.get("max_retries", 2))
        if s.get("last_error") and s.get("retry_count", 0) < max_r:
            return "sql_healer"
        if s.get("last_error"):
            return END
        return "strategy_advisor"

    g.set_entry_point("topical_guard")
    g.add_conditional_edges("topical_guard", lambda s: END if s.get("is_blocked") else "metric_resolver")
    g.add_conditional_edges("metric_resolver", lambda s: END if s.get("needs_clarification") else "sql_generator")
    g.add_edge("sql_generator", "ast_and_explain")
    g.add_conditional_edges("ast_and_explain", _route_after_ast)
    g.add_conditional_edges("execute_duckdb", _route_after_exec)
    g.add_edge("strategy_advisor", END)
    g.add_edge("sql_healer", "ast_and_explain")

    if use_checkpointer:
        global _checkpoint_conn, _pg_checkpoint_pool
        if db_path is None and is_postgres_configured():
            try:
                saver, pool = _create_postgres_checkpointer()
                _pg_checkpoint_pool = pool
                return g.compile(checkpointer=saver)
            except Exception:
                # Fallback an toàn về SqliteSaver nếu Neon tạm ngắt kết nối lúc cold-start
                pass
        saver, conn = _create_sqlite_checkpointer(db_path)
        if db_path is None:
            _checkpoint_conn = conn
        return g.compile(checkpointer=saver)
    return g.compile()
