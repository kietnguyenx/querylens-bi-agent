# src/api/schemas.py
from typing import Any
from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="Câu hỏi phân tích tiếng Việt/Anh")
    selected_metric: str | None = Field(
        default=None, description="Mã metric người dùng chọn sau bước HITL"
    )
    model: str | None = Field(default=None, description="Model router mong muốn (vllm | gemini)")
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
