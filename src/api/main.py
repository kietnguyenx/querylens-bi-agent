# src/api/main.py
import contextvars
import json
import math
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from src.agents.graph import build_querylens_graph, get_engine
from src.agents.llm_router import (
    aggregate_telemetry,
    current_llm_provider,
    request_telemetry_box,
)
from src.agents.sql_agent import PROMPT_VERSION, active_schema_override
from src.api.schemas import ExportRequest, ManualSqlRequest, QueryRequest, SessionSaveRequest
from src.api.services.dashboard_service import build_dashboard_payload
from src.api.services.query_cache import query_cache
from src.api.services.session_store import (
    clear_workspace_sessions,
    list_workspace_sessions,
    save_workspace_session,
)
from src.api.services.upload_service import (
    get_uploaded_datasets,
    ingest_uploaded_file,
    register_existing_uploads,
)
from src.config import BASE_DIR, get_settings
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.observability.tracing import build_langfuse_callback
from src.ui.exporter import export_audit_excel

app = FastAPI(
    title="QueryLens — Guardrailed Text-to-SQL & Autonomous BI Agent",
    version="1.3.0",
)

UI_DIR = BASE_DIR / "src" / "ui"
if UI_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

_graph = None


def get_graph():
    global _graph
    if _graph is None:
        _graph = build_querylens_graph()
    return _graph


def _sanitize_records(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chuyển NaN/Inf/Timestamp sang kiểu JSON an toàn cho Plotly & Frontend."""
    cleaned = []
    for row in rows:
        item = {}
        for k, v in row.items():
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                item[k] = None
            elif hasattr(v, "isoformat"):
                item[k] = v.isoformat()
            else:
                item[k] = v
        cleaned.append(item)
    return cleaned


def _format_graph_payload(
    result: dict[str, Any],
    telem_box: list,
    cache_hit: bool = False,
) -> dict[str, Any]:
    telem = aggregate_telemetry(telem_box)
    trace_steps = list(result.get("trace_steps", []))
    if not result.get("is_blocked") and not result.get("needs_clarification"):
        if cache_hit:
            trace_steps.append(f"⚡ Query Cache: Trả kết quả tức thì (0-token • $0.00 • {PROMPT_VERSION})")
        elif telem is not None:
            trace_steps.append(
                f"🤖 LLM Router: {telem.provider_label} • {telem.input_tokens}+{telem.output_tokens} tok • ${telem.cost_usd:.5f} • {PROMPT_VERSION}"
            )

    return {
        "is_blocked": result.get("is_blocked", False),
        "block_reason": result.get("block_reason", ""),
        "needs_clarification": result.get("needs_clarification", False),
        "clarification_question": result.get("clarification_question", ""),
        "clarification_options": result.get("clarification_options", []),
        "generated_sql": result.get("generated_sql", ""),
        "safe_sql": result.get("safe_sql", ""),
        "referenced_tables": result.get("referenced_tables", []),
        "estimated_rows": result.get("estimated_rows", 0),
        "latency_ms": result.get("latency_ms", 0.0),
        "retry_count": result.get("retry_count", 0),
        "last_error": result.get("last_error", ""),
        "insight_summary": result.get("insight_summary", ""),
        "chart_config": result.get("chart_config", {}),
        "query_result": _sanitize_records(result.get("query_result", [])),
        "trace_steps": trace_steps,
        "telemetry": telem.to_dict() if telem else None,
        "cache_hit": cache_hit,
    }


def _error_payload(exc: Exception) -> dict[str, Any]:
    return {
        "is_blocked": False,
        "block_reason": "",
        "needs_clarification": False,
        "clarification_question": "",
        "clarification_options": [],
        "generated_sql": "",
        "safe_sql": "",
        "referenced_tables": [],
        "estimated_rows": 0,
        "latency_ms": 0.0,
        "retry_count": 0,
        "last_error": str(exc),
        "insight_summary": "",
        "chart_config": {},
        "query_result": [],
        "trace_steps": [f"⚠️ Lỗi thực thi LLM/Agent: {exc}"],
        "telemetry": None,
        "cache_hit": False,
    }


@app.get("/")
def serve_index():
    index_path = UI_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Không tìm thấy src/ui/index.html")
    return FileResponse(str(index_path))


@app.get("/api/health")
def health_check():
    settings = get_settings()
    engine = get_engine()
    cur = engine.cursor()
    try:
        tables = [r[0] for r in cur.execute("SHOW TABLES").fetchall()]
    finally:
        cur.close()
    return {
        "status": "ok",
        "version": app.version,
        "prompt_version": PROMPT_VERSION,
        "engine": "DuckDB OLAP (Read-Only Guarded, Thread-Safe)",
        "llm_provider": settings.llm_provider,
        "tables_loaded": len(tables),
        "tables": tables,
    }


@app.get("/api/dashboard")
def get_dashboard(dataset: str = "olist"):
    return build_dashboard_payload(dataset)


@app.post("/api/datasets/upload")
async def upload_dataset(file: UploadFile = File(...)):
    try:
        content = await file.read()
        meta = ingest_uploaded_file(file.filename or "dataset.csv", content)
        query_cache.clear()
        return {"status": "ok", "dataset": meta}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi xử lý file dữ liệu: {exc}") from exc


@app.post("/api/query")
def run_query(req: QueryRequest):
    register_existing_uploads()
    use_cache = (not req.bypass_cache) and (len(req.conversation_history) == 0)
    if use_cache:
        cached = query_cache.get(req.dataset, req.query, req.selected_metric, req.model)
        if cached is not None:
            cached["cache_hit"] = True
            steps = list(cached.get("trace_steps", []))
            if not any("Query Cache" in s for s in steps):
                steps.append(f"⚡ Query Cache: Trả kết quả tức thì (0-token • $0.00 • {PROMPT_VERSION})")
            cached["trace_steps"] = steps
            return cached

    graph = get_graph()
    initial_state = {
        "user_query": req.query,
        "selected_metric": req.selected_metric,
        "conversation_history": [t.model_dump() for t in req.conversation_history[-3:]],
        "trace_steps": [],
        "retry_count": 0,
    }
    uploaded_map = get_uploaded_datasets()
    schema_override = uploaded_map[req.dataset]["schema_summary"] if req.dataset in uploaded_map else None

    telem_box: list = []
    llm_token = current_llm_provider.set(req.model or None)
    schema_token = active_schema_override.set(schema_override)
    telem_token = request_telemetry_box.set(telem_box)

    lf_cb = build_langfuse_callback(
        tags=["querylens", req.dataset, PROMPT_VERSION],
        metadata={"dataset": req.dataset, "prompt_version": PROMPT_VERSION},
    )
    invoke_cfg = {"callbacks": [lf_cb]} if lf_cb is not None else None
    try:
        result = graph.invoke(initial_state, config=invoke_cfg) if invoke_cfg else graph.invoke(initial_state)
    except Exception as exc:
        return _error_payload(exc)
    finally:
        current_llm_provider.reset(llm_token)
        active_schema_override.reset(schema_token)
        request_telemetry_box.reset(telem_token)

    payload = _format_graph_payload(result, telem_box, cache_hit=False)
    if (
        use_cache
        and not payload["is_blocked"]
        and not payload["needs_clarification"]
        and not payload["last_error"]
        and payload["query_result"]
    ):
        query_cache.set(req.dataset, req.query, payload, req.selected_metric, req.model)
    return payload


@app.post("/api/query/stream")
def run_query_stream(req: QueryRequest):
    """Server-Sent Events (SSE) stream từng bước thực thi của LangGraph theo thời gian thực."""
    register_existing_uploads()

    def _sse(event: str, data: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    def event_generator():
        use_cache = (not req.bypass_cache) and (len(req.conversation_history) == 0)
        if use_cache:
            cached = query_cache.get(req.dataset, req.query, req.selected_metric, req.model)
            if cached is not None:
                cached["cache_hit"] = True
                steps = list(cached.get("trace_steps", []))
                if not any("Query Cache" in s for s in steps):
                    steps.append(f"⚡ Query Cache: Trả kết quả tức thì (0-token • $0.00 • {PROMPT_VERSION})")
                cached["trace_steps"] = steps
                yield _sse("step", {"node": "query_cache", "message": "⚡ Query Cache Hit — trả kết quả trong < 5ms (0-token)"})
                yield _sse("result", cached)
                return

        graph = get_graph()
        initial_state = {
            "user_query": req.query,
            "selected_metric": req.selected_metric,
            "conversation_history": [t.model_dump() for t in req.conversation_history[-3:]],
            "trace_steps": [],
            "retry_count": 0,
        }
        uploaded_map = get_uploaded_datasets()
        schema_override = uploaded_map[req.dataset]["schema_summary"] if req.dataset in uploaded_map else None

        telem_box: list = []
        lf_cb = build_langfuse_callback(
            tags=["querylens", "sse", req.dataset, PROMPT_VERSION],
            metadata={"dataset": req.dataset, "prompt_version": PROMPT_VERSION},
        )
        stream_cfg = {"callbacks": [lf_cb]} if lf_cb is not None else None
        merged_state: dict[str, Any] = dict(initial_state)

        # Tạo 1 Context riêng cho toàn bộ vòng đời generator SSE (tránh lỗi Token khác Context giữa các yield của Starlette)
        ctx = contextvars.copy_context()

        def _setup_ctx():
            current_llm_provider.set(req.model or None)
            active_schema_override.set(schema_override)
            request_telemetry_box.set(telem_box)
            return (
                graph.stream(initial_state, config=stream_cfg, stream_mode="updates")
                if stream_cfg
                else graph.stream(initial_state, stream_mode="updates")
            )

        _sentinel = object()
        try:
            iterator = ctx.run(_setup_ctx)
            while True:
                chunk = ctx.run(next, iterator, _sentinel)
                if chunk is _sentinel:
                    break
                for node_name, update in chunk.items():
                    if isinstance(update, dict):
                        merged_state.update(update)
                        node_steps = update.get("trace_steps") or []
                        msg = node_steps[-1] if node_steps else f"Hoàn tất bước {node_name}"
                        yield _sse("step", {"node": node_name, "message": msg})
        except Exception as exc:
            yield _sse("result", _error_payload(exc))
            return

        payload = _format_graph_payload(merged_state, telem_box, cache_hit=False)
        if (
            use_cache
            and not payload["is_blocked"]
            and not payload["needs_clarification"]
            and not payload["last_error"]
            and payload["query_result"]
        ):
            query_cache.set(req.dataset, req.query, payload, req.selected_metric, req.model)
        yield _sse("result", payload)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/sql/execute")
def execute_manual_sql(req: ManualSqlRequest):
    """
    Cho phép Data Analyst sửa trực tiếp SQL trên Workbench và chạy lại qua
    AST Validator -> EXPLAIN Cost-Gate -> DuckDB (0-token LLM).
    """
    register_existing_uploads()
    steps: list[str] = ["✏️ Manual SQL Editor: Chạy lại truy vấn (0-token LLM)"]

    ast_res = validate_sql_ast(req.sql)
    if not ast_res.is_valid:
        steps.append(f"🚫 AST Validator: {ast_res.reason}")
        return {
            "is_blocked": True,
            "block_reason": ast_res.reason,
            "needs_clarification": False,
            "generated_sql": req.sql,
            "safe_sql": "",
            "referenced_tables": [],
            "estimated_rows": 0,
            "latency_ms": 0.0,
            "retry_count": 0,
            "last_error": ast_res.reason,
            "insight_summary": "",
            "chart_config": {},
            "query_result": [],
            "trace_steps": steps,
            "telemetry": None,
            "cache_hit": False,
        }

    engine = get_engine()
    gate = check_explain_cost_gate(engine.conn, ast_res.safe_sql, ast_res.referenced_tables)
    if not gate.passed:
        steps.append(f"⚡ EXPLAIN Cost-Gate: {gate.reason}")
        return {
            "is_blocked": True,
            "block_reason": gate.reason,
            "needs_clarification": False,
            "generated_sql": req.sql,
            "safe_sql": ast_res.safe_sql,
            "referenced_tables": ast_res.referenced_tables,
            "estimated_rows": gate.estimated_rows,
            "latency_ms": 0.0,
            "retry_count": 0,
            "last_error": gate.reason,
            "insight_summary": "",
            "chart_config": {},
            "query_result": [],
            "trace_steps": steps,
            "telemetry": None,
            "cache_hit": False,
        }

    steps.append(f"✅ AST + EXPLAIN Gate: An toàn (~{gate.estimated_rows:,} dòng)")
    try:
        df, latency_ms = engine.execute_safe(ast_res.safe_sql)
        steps.append(f"🦆 DuckDB Executor: {len(df)} dòng trong {latency_ms} ms")
        return {
            "is_blocked": False,
            "block_reason": "",
            "needs_clarification": False,
            "generated_sql": req.sql,
            "safe_sql": ast_res.safe_sql,
            "referenced_tables": ast_res.referenced_tables,
            "estimated_rows": gate.estimated_rows,
            "latency_ms": latency_ms,
            "retry_count": 0,
            "last_error": "",
            "insight_summary": f"Đã thực thi trực tiếp câu SQL do bạn chỉnh sửa ({len(df)} dòng trong {latency_ms} ms, 0 token LLM).",
            "chart_config": {},
            "query_result": _sanitize_records(df.to_dict(orient="records")),
            "trace_steps": steps,
            "telemetry": None,
            "cache_hit": False,
        }
    except Exception as exc:
        steps.append(f"⚠️ DuckDB Error: {exc}")
        return _error_payload(exc) | {"generated_sql": req.sql, "safe_sql": ast_res.safe_sql, "trace_steps": steps}


@app.post("/api/export/excel")
def export_excel(req: ExportRequest):
    data = export_audit_excel(
        rows=req.rows,
        user_query=req.user_query,
        safe_sql=req.safe_sql,
        latency_ms=req.latency_ms,
        trace_steps=req.trace_steps,
    )
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="QueryLens_Audit_Report.xlsx"'},
    )


@app.get("/api/sessions/{workspace_id}")
def get_sessions(workspace_id: str):
    try:
        items = list_workspace_sessions(workspace_id)
        return {"workspace_id": workspace_id, "sessions": items}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sessions/{workspace_id}")
def upsert_session(workspace_id: str, req: SessionSaveRequest):
    try:
        save_workspace_session(
            workspace_id=workspace_id,
            session_id=req.id,
            dataset=req.dataset,
            query=req.query,
            timestamp=req.timestamp,
            response=req.response,
        )
        return {"status": "saved", "workspace_id": workspace_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/sessions/{workspace_id}")
def delete_sessions(workspace_id: str):
    try:
        clear_workspace_sessions(workspace_id)
        return {"status": "cleared", "workspace_id": workspace_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
