# src/api/main.py
import contextvars
import hmac
import json
import logging
import math
from typing import Any

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from src.agents.graph import build_querylens_graph, get_engine
from src.agents.llm_router import (
    aggregate_telemetry,
    current_llm_provider,
    request_telemetry_box,
)
from src.agents.sql_agent import PROMPT_VERSION, active_schema_override
from src.agents.strategy_agent import generate_strategy_brief
from src.analytics.playbooks import run_auto_playbooks
from src.api.limiter import limiter
from src.api.schemas import (
    ContextDocRequest,
    DatabaseConnectRequest,
    ExportRequest,
    GoogleSheetConnectRequest,
    ManualSqlRequest,
    NotifyReportRequest,
    QueryRequest,
    SessionSaveRequest,
)
from src.api.services.dashboard_service import build_dashboard_payload
from src.api.services.query_cache import query_cache
from src.api.services.session_store import (
    clear_workspace_sessions,
    delete_workspace_session,
    list_workspace_sessions,
    save_workspace_session,
)
from src.api.services.upload_service import (
    delete_uploaded_dataset,
    get_uploaded_datasets,
    ingest_uploaded_file,
    register_existing_uploads,
)
from src.config import BASE_DIR, get_settings
from src.connectors.manager import (
    attach_external_database,
    connect_google_sheet,
    delete_connector,
    list_connectors,
    register_all_connectors,
)
from src.context.kb_store import (
    add_context_doc,
    delete_context_doc,
    ingest_context_file,
    list_context_docs,
)
from src.guardrails.ast_validator import validate_sql_ast
from src.guardrails.explain_gate import check_explain_cost_gate
from src.integrations.notifier import get_integration_status, send_report_notification
from src.observability.tracing import build_langfuse_callback
from src.olap.schema_linker import link_relevant_tables
from src.ui.exporter import export_audit_excel

logger = logging.getLogger("querylens.api")

_OPENAPI_PATHS = frozenset({"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"})
_INTERNAL_META_KEYS = frozenset(
    {
        "parquet_path",
        "table_parquet_map",
        "db_alias",
        "schema_summary",
        "connection_uri",
        "source_url",
    }
)
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}

_INITIAL_PUBLIC_MODE = get_settings().public_demo_mode

app = FastAPI(
    title="QueryLens",
    docs_url=None if _INITIAL_PUBLIC_MODE else "/docs",
    redoc_url=None if _INITIAL_PUBLIC_MODE else "/redoc",
    openapi_url=None if _INITIAL_PUBLIC_MODE else "/openapi.json",
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})


@app.middleware("http")
async def _enterprise_security_middleware(request: Request, call_next):
    if get_settings().public_demo_mode and request.url.path in _OPENAPI_PATHS:
        resp = JSONResponse(status_code=404, content={"detail": "Not Found"})
    else:
        resp = await call_next(request)

    for hdr, val in _SECURITY_HEADERS.items():
        resp.headers.setdefault(hdr, val)
    if request.url.path.startswith("/api/") and "cache-control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-store"
    return resp


UI_DIR = BASE_DIR / "src" / "ui"
if UI_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

_graph = None


def get_graph():
    global _graph
    if _graph is None:
        _graph = build_querylens_graph(use_checkpointer=True)
    return _graph


def _has_valid_admin_key(request: Request) -> bool:
    expected = (get_settings().admin_api_key or "").strip()
    if not expected:
        return False
    provided = (request.headers.get("X-Admin-Key") or "").strip()
    return bool(provided) and hmac.compare_digest(provided, expected)


def _require_internal_access(request: Request) -> None:
    """Khóa các endpoint vận hành/chẩn đoán nội bộ ở chế độ Public hoặc khi đã cài ADMIN_API_KEY."""
    settings = get_settings()
    if settings.public_demo_mode:
        if not _has_valid_admin_key(request):
            raise HTTPException(status_code=404, detail="Not Found")
        return
    if (settings.admin_api_key or "").strip() and not _has_valid_admin_key(request):
        raise HTTPException(status_code=403, detail="Forbidden")


def _sanitize_dataset_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """Loại bỏ đường dẫn ổ đĩa, alias nội bộ và prompt schema khỏi API response công khai."""
    return {k: v for k, v in meta.items() if k not in _INTERNAL_META_KEYS}


def _friendly_execution_error(exc: Exception) -> str:
    """Chuyển ngoại lệ hệ thống thành thông báo an toàn cho người dùng, không rò rỉ nội bộ."""
    raw = str(exc).lower()
    if any(k in raw for k in ("hf_token", "openrouter_api_key", "gemini_api_key", "connection refused", "vllm")):
        return (
            "Mô hình AI đã chọn hiện chưa được kích hoạt trên hệ thống. "
            "Vui lòng chuyển về mô hình mặc định và thử lại."
        )
    if any(k in raw for k in ("429", "resource_exhausted", "rate limit", "quota")):
        return "Hệ thống AI đang tạm thời quá tải lưu lượng. Vui lòng đợi vài giây rồi thử lại."
    return "Không thể hoàn tất yêu cầu vào lúc này. Vui lòng kiểm tra lại câu hỏi hoặc thử lại sau."


def _sanitize_last_error(msg: str) -> str:
    if not msg:
        return ""
    if not get_settings().public_demo_mode:
        return msg
    lowered = msg.lower()
    sensitive_markers = (".env", "postgresql://", "traceback", "/opt/", "c:\\", "d:\\", "_api_key", "hf_token")
    if any(m in lowered for m in sensitive_markers):
        return "Không thể hoàn tất thực thi truy vấn. Vui lòng kiểm tra lại yêu cầu hoặc thử lại sau."
    return msg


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
    is_public = get_settings().public_demo_mode
    telem = aggregate_telemetry(telem_box)
    trace_steps = list(result.get("trace_steps", []))
    if not result.get("is_blocked") and not result.get("needs_clarification"):
        if cache_hit:
            trace_steps.append(
                "⚡ Query Cache: Trả kết quả tức thì (< 5ms)"
                if is_public
                else "⚡ Query Cache: Trả kết quả tức thì (0-token • $0.00)"
            )
        elif telem is not None:
            trace_steps.append(
                f"🤖 AI Engine: Hoàn tất tổng hợp & kiểm định ({telem.latency_ms:.0f} ms)"
                if is_public
                else f"🤖 LLM Router: {telem.provider_label} • {telem.input_tokens}+{telem.output_tokens} tok • ${telem.cost_usd:.5f}"
            )

    return {
        "is_blocked": result.get("is_blocked", False),
        "block_reason": result.get("block_reason", ""),
        "needs_clarification": result.get("needs_clarification", False),
        "clarification_question": result.get("clarification_question", ""),
        "clarification_options": result.get("clarification_options", []),
        "needs_cost_approval": result.get("needs_cost_approval", False),
        "cost_approval_message": result.get("cost_approval_message", ""),
        "generated_sql": result.get("generated_sql", ""),
        "safe_sql": result.get("safe_sql", ""),
        "referenced_tables": result.get("referenced_tables", []),
        "estimated_rows": result.get("estimated_rows", 0),
        "latency_ms": result.get("latency_ms", 0.0),
        "retry_count": result.get("retry_count", 0),
        "last_error": _sanitize_last_error(result.get("last_error", "")),
        "insight_summary": result.get("insight_summary", ""),
        "python_playbooks": result.get("python_playbooks") or {},
        "strategy_brief": result.get("strategy_brief") or None,
        "chart_config": result.get("chart_config", {}),
        "query_result": _sanitize_records(result.get("query_result", [])),
        "trace_steps": trace_steps,
        "telemetry": None if is_public else (telem.to_dict() if telem else None),
        "cache_hit": cache_hit,
    }


def _error_payload(exc: Exception) -> dict[str, Any]:
    logger.exception("Query execution failed")
    safe_msg = _friendly_execution_error(exc)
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
        "last_error": safe_msg,
        "insight_summary": "",
        "chart_config": {},
        "query_result": [],
        "trace_steps": [f"⚠️ {safe_msg}"],
        "telemetry": None,
        "cache_hit": False,
    }


@app.get("/")
def serve_index():
    index_path = UI_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Resource not found")
    return FileResponse(str(index_path))


@app.get("/api/health")
def health_check():
    """Minimal enterprise readiness probe — không để lộ kiến trúc, database hay tên bảng nội bộ."""
    engine = get_engine()
    cur = engine.cursor()
    try:
        cur.execute("SELECT 1").fetchone()
    except Exception:
        logger.exception("Health check probe failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    finally:
        cur.close()
    return {"status": "ok"}


@app.get("/api/cache/stats", dependencies=[Depends(_require_internal_access)])
def cache_stats_endpoint():
    """Thống kê vận hành nội bộ của Query Cache (yêu cầu quyền nội bộ hoặc X-Admin-Key)."""
    return query_cache.stats()


@app.get("/api/dashboard")
def get_dashboard(dataset: str = "olist"):
    return build_dashboard_payload(dataset)


@app.post("/api/datasets/upload")
@limiter.limit("15/minute")
async def upload_dataset(request: Request, file: UploadFile = File(...)):
    try:
        content = await file.read()
        meta = ingest_uploaded_file(file.filename or "dataset.csv", content)
        query_cache.clear()
        return {"status": "ok", "dataset": _sanitize_dataset_meta(meta)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Dataset upload failed")
        raise HTTPException(
            status_code=500,
            detail="Không thể xử lý tệp dữ liệu. Vui lòng kiểm tra định dạng tệp và thử lại.",
        ) from exc


@app.get("/api/connectors")
def get_connectors_endpoint():
    register_existing_uploads()
    register_all_connectors()
    return {
        "connectors": [_sanitize_dataset_meta(m) for m in list_connectors().values()],
        "uploads": [_sanitize_dataset_meta(m) for m in get_uploaded_datasets().values()],
    }


@app.post("/api/connectors/database")
@limiter.limit("10/minute")
def connect_database_endpoint(request: Request, req: DatabaseConnectRequest):
    if get_settings().public_demo_mode:
        raise HTTPException(
            status_code=403,
            detail=(
                "Kết nối trực tiếp cơ sở dữ liệu nội bộ chỉ khả dụng trên phiên bản triển khai nội bộ (On-Premise). "
                "Vui lòng tải tệp dữ liệu (.CSV/.XLSX/.Parquet) hoặc kết nối Google Sheets."
            ),
        )
    try:
        meta = attach_external_database(req.name, req.db_type, req.connection_uri)
        query_cache.clear()
        return {"status": "ok", "dataset": _sanitize_dataset_meta(meta)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Database connector attach failed")
        raise HTTPException(
            status_code=500,
            detail="Không thể thiết lập kết nối cơ sở dữ liệu. Vui lòng kiểm tra lại thông tin kết nối.",
        ) from exc


@app.post("/api/connectors/gsheet")
@limiter.limit("15/minute")
def connect_gsheet_endpoint(request: Request, req: GoogleSheetConnectRequest):
    try:
        meta = connect_google_sheet(req.name, req.sheet_url)
        query_cache.clear()
        return {"status": "ok", "dataset": _sanitize_dataset_meta(meta)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Google Sheet sync failed")
        raise HTTPException(
            status_code=500,
            detail="Không thể đồng bộ Google Sheets. Vui lòng kiểm tra liên kết và quyền xem công khai.",
        ) from exc


@app.delete("/api/connectors/{source_id}")
def delete_connector_endpoint(source_id: str):
    removed = delete_connector(source_id) or delete_uploaded_dataset(source_id)
    if not removed:
        raise HTTPException(status_code=404, detail="Không tìm thấy nguồn dữ liệu được yêu cầu.")
    query_cache.clear()
    return {"status": "deleted", "id": source_id}


@app.get("/api/context")
def get_context_docs_endpoint():
    return {"docs": list_context_docs()}


@app.post("/api/context")
@limiter.limit("30/minute")
def add_context_doc_endpoint(request: Request, req: ContextDocRequest):
    try:
        doc = add_context_doc(req.title, req.content)
        query_cache.clear()
        return {"status": "ok", "doc": doc}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/context/upload")
@limiter.limit("15/minute")
async def upload_context_doc_endpoint(request: Request, file: UploadFile = File(...)):
    try:
        content = await file.read()
        doc = ingest_context_file(file.filename or "context.txt", content)
        query_cache.clear()
        return {"status": "ok", "doc": doc}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Context document upload failed")
        raise HTTPException(
            status_code=500,
            detail="Không thể đọc tệp tài liệu bối cảnh. Vui lòng kiểm tra định dạng tệp và thử lại.",
        ) from exc


@app.delete("/api/context/{doc_id}")
def delete_context_doc_endpoint(doc_id: str):
    if not delete_context_doc(doc_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy tài liệu bối cảnh.")
    query_cache.clear()
    return {"status": "deleted", "id": doc_id}


@app.get("/api/integrations/status", dependencies=[Depends(_require_internal_access)])
def integration_status_endpoint():
    return get_integration_status()


@app.post("/api/integrations/notify")
@limiter.limit("15/minute")
def notify_report_endpoint(request: Request, req: NotifyReportRequest):
    if get_settings().public_demo_mode and not _has_valid_admin_key(request):
        raise HTTPException(
            status_code=403,
            detail="Tính năng gửi báo cáo tự động tới kênh nội bộ chỉ khả dụng khi triển khai nội bộ doanh nghiệp.",
        )
    try:
        return send_report_notification(
            channel=req.channel,
            query=req.query,
            dataset=req.dataset,
            insight_summary=req.insight_summary,
            strategy_brief=req.strategy_brief,
            playbooks=req.python_playbooks,
            latency_ms=req.latency_ms,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Notification delivery failed")
        raise HTTPException(
            status_code=502,
            detail="Không thể gửi thông báo tới kênh tích hợp. Vui lòng thử lại sau.",
        ) from exc


def _resolve_dynamic_schema_override(dataset_id: str, user_query: str) -> str | None:
    """Dùng BM25 Schema Linker chọn Top-K bảng liên quan nhất (ẩn PII + kèm Column Value Profiling)."""
    uploaded_map = get_uploaded_datasets()
    if dataset_id in uploaded_map:
        return uploaded_map[dataset_id]["schema_summary"]

    connectors_map = list_connectors()
    if dataset_id in connectors_map:
        cn = connectors_map[dataset_id]
        tables_info = cn.get("tables_info") or {}
        schema_map = {t: info.get("columns", []) for t, info in tables_info.items()}
        profiles_map = {t: info.get("column_profiles", {}) for t, info in tables_info.items()}
        pii_cols = set((cn.get("pii_columns") or {}).keys())
        _, schema_prompt = link_relevant_tables(
            query=user_query,
            table_schemas=schema_map,
            top_k=6,
            extra_forbidden_cols=pii_cols,
            column_profiles=profiles_map,
        )
        return schema_prompt
    return None


@app.post("/api/query")
@limiter.limit("30/minute")
def run_query(request: Request, req: QueryRequest):
    register_existing_uploads()
    register_all_connectors()
    is_public = get_settings().public_demo_mode
    cache_model_key = f"{req.model or 'default'}:mkt={int(req.enable_market_search)}"
    use_cache = (not req.bypass_cache) and (not req.cost_approved) and (len(req.conversation_history) == 0)
    if use_cache:
        cached = query_cache.get(req.dataset, req.query, req.selected_metric, cache_model_key)
        if cached is not None:
            cached["cache_hit"] = True
            if is_public:
                cached["telemetry"] = None
            steps = list(cached.get("trace_steps", []))
            if not any("Query Cache" in s for s in steps):
                steps.append(
                    "⚡ Query Cache: Trả kết quả tức thì (< 5ms)"
                    if is_public
                    else "⚡ Query Cache: Trả kết quả tức thì (0-token • $0.00)"
                )
            cached["trace_steps"] = steps
            return cached

    graph = get_graph()
    initial_state = {
        "user_query": req.query,
        "selected_metric": req.selected_metric,
        "cost_approved": req.cost_approved,
        "enable_market_search": req.enable_market_search,
        "conversation_history": [t.model_dump() for t in req.conversation_history[-3:]],
        "trace_steps": [],
        "retry_count": 0,
    }
    schema_override = _resolve_dynamic_schema_override(req.dataset, req.query)

    telem_box: list = []
    llm_token = current_llm_provider.set(req.model or None)
    schema_token = active_schema_override.set(schema_override)
    telem_token = request_telemetry_box.set(telem_box)

    lf_cb = build_langfuse_callback(
        tags=["querylens", req.dataset, PROMPT_VERSION],
        metadata={"dataset": req.dataset, "prompt_version": PROMPT_VERSION},
    )
    thread_id = f"{(req.workspace_id or 'default').strip()}:{req.dataset}"
    invoke_cfg: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
    if lf_cb is not None:
        invoke_cfg["callbacks"] = [lf_cb]
    try:
        result = graph.invoke(initial_state, config=invoke_cfg)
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
        and not payload["needs_cost_approval"]
        and not payload["last_error"]
        and payload["query_result"]
    ):
        query_cache.set(req.dataset, req.query, payload, req.selected_metric, cache_model_key)
    return payload


@app.post("/api/query/stream")
@limiter.limit("30/minute")
def run_query_stream(request: Request, req: QueryRequest):
    """Server-Sent Events (SSE) stream từng bước thực thi của LangGraph theo thời gian thực."""
    register_existing_uploads()
    register_all_connectors()
    is_public = get_settings().public_demo_mode

    def _sse(event: str, data: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    def event_generator():
        cache_model_key = f"{req.model or 'default'}:mkt={int(req.enable_market_search)}"
        use_cache = (not req.bypass_cache) and (not req.cost_approved) and (len(req.conversation_history) == 0)
        if use_cache:
            cached = query_cache.get(req.dataset, req.query, req.selected_metric, cache_model_key)
            if cached is not None:
                cached["cache_hit"] = True
                if is_public:
                    cached["telemetry"] = None
                steps = list(cached.get("trace_steps", []))
                if not any("Query Cache" in s for s in steps):
                    steps.append(
                        "⚡ Query Cache: Trả kết quả tức thì (< 5ms)"
                        if is_public
                        else "⚡ Query Cache: Trả kết quả tức thì (0-token • $0.00)"
                    )
                cached["trace_steps"] = steps
                yield _sse("step", {"node": "query_cache", "message": "⚡ Query Cache Hit — trả kết quả trong < 5ms"})
                yield _sse("result", cached)
                return

        graph = get_graph()
        initial_state = {
            "user_query": req.query,
            "selected_metric": req.selected_metric,
            "cost_approved": req.cost_approved,
            "enable_market_search": req.enable_market_search,
            "conversation_history": [t.model_dump() for t in req.conversation_history[-3:]],
            "trace_steps": [],
            "retry_count": 0,
        }
        schema_override = _resolve_dynamic_schema_override(req.dataset, req.query)

        telem_box: list = []
        lf_cb = build_langfuse_callback(
            tags=["querylens", "sse", req.dataset, PROMPT_VERSION],
            metadata={"dataset": req.dataset, "prompt_version": PROMPT_VERSION},
        )
        thread_id = f"{(req.workspace_id or 'default').strip()}:{req.dataset}"
        stream_cfg: dict[str, Any] = {"configurable": {"thread_id": thread_id}}
        if lf_cb is not None:
            stream_cfg["callbacks"] = [lf_cb]
        merged_state: dict[str, Any] = dict(initial_state)

        # Tạo 1 Context riêng cho toàn bộ vòng đời generator SSE (tránh lỗi Token khác Context giữa các yield của Starlette)
        ctx = contextvars.copy_context()

        def _setup_ctx():
            current_llm_provider.set(req.model or None)
            active_schema_override.set(schema_override)
            request_telemetry_box.set(telem_box)
            return graph.stream(initial_state, config=stream_cfg, stream_mode="updates")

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
            query_cache.set(req.dataset, req.query, payload, req.selected_metric, cache_model_key)
        yield _sse("result", payload)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/sql/execute")
@limiter.limit("60/minute")
def execute_manual_sql(request: Request, req: ManualSqlRequest):
    """
    Cho phép Data Analyst sửa trực tiếp SQL trên Workbench và chạy lại qua
    AST Validator -> EXPLAIN Cost-Gate -> DuckDB -> Python Playbooks (0-token LLM).
    """
    register_existing_uploads()
    register_all_connectors()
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
        rows = _sanitize_records(df.to_dict(orient="records"))
        steps.append(f"🦆 DuckDB Executor: {len(rows)} dòng trong {latency_ms} ms")

        summary = f"Đã thực thi trực tiếp câu SQL do bạn chỉnh sửa ({len(rows)} dòng trong {latency_ms} ms, 0 token LLM)."
        playbooks = run_auto_playbooks(rows)
        brief_dict = None
        if rows:
            if playbooks:
                steps.append(f"📈 Python Playbooks: Đã tính toán định lượng ({', '.join(playbooks.keys())})")
            brief_dict = generate_strategy_brief(
                user_query="Phân tích từ SQL chỉnh sửa trực tiếp",
                rows=rows,
                insight_summary=summary,
                playbooks=playbooks,
                use_llm=False,
            ).model_dump()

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
            "insight_summary": summary,
            "chart_config": {},
            "query_result": rows,
            "python_playbooks": playbooks,
            "strategy_brief": brief_dict,
            "trace_steps": steps,
            "telemetry": None,
            "cache_hit": False,
        }
    except Exception as exc:
        logger.exception("Manual SQL execution failed")
        safe_sql_err = "Câu lệnh SQL chưa hợp lệ hoặc tham chiếu cột/bảng không tồn tại. Vui lòng kiểm tra lại cú pháp."
        steps.append(f"⚠️ SQL Execution Error: {safe_sql_err}")
        return _error_payload(exc) | {
            "generated_sql": req.sql,
            "safe_sql": ast_res.safe_sql,
            "last_error": safe_sql_err,
            "trace_steps": steps,
        }


@app.post("/api/export/excel")
@limiter.limit("30/minute")
def export_excel(request: Request, req: ExportRequest):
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


@app.delete("/api/sessions/{workspace_id}/{session_id}")
def delete_single_session(workspace_id: str, session_id: str):
    try:
        deleted = delete_workspace_session(workspace_id, session_id)
        return {"status": "deleted" if deleted else "not_found", "workspace_id": workspace_id, "id": session_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/sessions/{workspace_id}")
def delete_sessions(workspace_id: str):
    try:
        clear_workspace_sessions(workspace_id)
        return {"status": "cleared", "workspace_id": workspace_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
