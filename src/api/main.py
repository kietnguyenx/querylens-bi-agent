# src/api/main.py
import math
from typing import Any
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from src.agents.graph import build_querylens_graph, get_engine
from src.agents.llm_router import current_llm_provider, last_used_provider
from src.agents.sql_agent import active_schema_override
from src.api.schemas import ExportRequest, QueryRequest, SessionSaveRequest
from src.api.services.dashboard_service import build_dashboard_payload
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
from src.ui.exporter import export_audit_excel

app = FastAPI(
    title="QueryLens — Guardrailed Text-to-SQL & Autonomous BI Agent",
    version="1.0.0",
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
        "engine": "DuckDB OLAP (Read-Only Guarded)",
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
        return {"status": "ok", "dataset": meta}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi xử lý file dữ liệu: {exc}")


@app.post("/api/query")
def run_query(req: QueryRequest):
    register_existing_uploads()
    graph = get_graph()
    initial_state = {
        "user_query": req.query,
        "selected_metric": req.selected_metric,
        "trace_steps": [],
        "retry_count": 0,
    }
    uploaded_map = get_uploaded_datasets()
    schema_override = uploaded_map[req.dataset]["schema_summary"] if req.dataset in uploaded_map else None

    llm_token = current_llm_provider.set(req.model or None)
    schema_token = active_schema_override.set(schema_override)
    try:
        result = graph.invoke(initial_state)
    except Exception as exc:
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
        }
    finally:
        current_llm_provider.reset(llm_token)
        active_schema_override.reset(schema_token)

    trace_steps = list(result.get("trace_steps", []))
    if not result.get("is_blocked") and not result.get("needs_clarification"):
        trace_steps.append(f"🤖 LLM Router: {last_used_provider.get()}")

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
    }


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
        raise HTTPException(status_code=400, detail=str(exc))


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
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/sessions/{workspace_id}")
def delete_sessions(workspace_id: str):
    try:
        clear_workspace_sessions(workspace_id)
        return {"status": "cleared", "workspace_id": workspace_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
