# src/api/schemas.py
from typing import Any

from pydantic import BaseModel, Field


class HistoryTurn(BaseModel):
    query: str = ""
    sql: str = ""


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Câu hỏi phân tích tiếng Việt/Anh")
    selected_metric: str | None = Field(
        default=None, description="Mã metric người dùng chọn sau bước HITL"
    )
    model: str | None = Field(default=None, description="Model router mong muốn (gemini | huggingface | openrouter | vllm)")
    dataset: str = Field(default="olist", description="ID bộ dữ liệu đang chọn")
    workspace_id: str | None = Field(
        default=None, description="ID phiên làm việc làm thread_id cho LangGraph SqliteSaver"
    )
    cost_approved: bool = Field(
        default=False, description="Xác nhận HITL cho phép chạy truy vấn vượt ngưỡng cảnh báo mềm EXPLAIN"
    )
    enable_market_search: bool = Field(
        default=False, description="Bật Google Search Grounding để đối chiếu bối cảnh thị trường kèm URL trích dẫn"
    )
    conversation_history: list[HistoryTurn] = Field(
        default_factory=list,
        description="Ngữ cảnh 1-3 lượt hỏi gần nhất để hỗ trợ hỏi đào sâu đa lượt",
    )
    bypass_cache: bool = Field(default=False, description="Bỏ qua Query Cache nếu muốn gọi mới hoàn toàn")


class DatabaseConnectRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=40, description="Tên hiển thị nguồn DB công ty")
    db_type: str = Field(..., description="postgres | mysql | sqlite")
    connection_uri: str = Field(..., min_length=3, description="Connection URI hoặc đường dẫn file SQLite")


class GoogleSheetConnectRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=40, description="Tên hiển thị bảng Google Sheets")
    sheet_url: str = Field(..., min_length=10, description="Link Google Sheets (bật xem qua liên kết)")


class ContextDocRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=80, description="Tên tài liệu KPI / Ngân sách")
    content: str = Field(..., min_length=5, description="Nội dung mục tiêu KPI, ngân sách, bối cảnh công ty")


class NotifyReportRequest(BaseModel):
    channel: str = Field(..., description="telegram | slack")
    query: str = Field(..., min_length=1)
    dataset: str = "olist"
    insight_summary: str = ""
    strategy_brief: dict[str, Any] | None = None
    python_playbooks: dict[str, Any] | None = None
    latency_ms: float = 0.0


class ManualSqlRequest(BaseModel):
    sql: str = Field(..., min_length=1, description="Câu SQL do Analyst chỉnh sửa trực tiếp trên Workbench")
    dataset: str = Field(default="olist", description="ID bộ dữ liệu đang chọn")


class ExportRequest(BaseModel):
    rows: list[dict[str, Any]] = Field(default_factory=list)
    user_query: str = ""
    safe_sql: str = ""
    latency_ms: float = 0.0
    trace_steps: list[str] = Field(default_factory=list)


class SessionSaveRequest(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    dataset: str = "olist"
    query: str = Field(..., min_length=1)
    timestamp: str = ""
    response: dict[str, Any] = Field(default_factory=dict)
