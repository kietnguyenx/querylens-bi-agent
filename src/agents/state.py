# src/agents/state.py
from typing import Any, TypedDict

from pydantic import BaseModel, Field


class SQLPlanOutput(BaseModel):
    """Ép kiểu đầu ra có cấu trúc khi LLM sinh SQL."""
    intent: str = Field(description="normal_sql | driver_analysis")
    sql: str = Field(description="Câu lệnh SELECT DuckDB hợp lệ")
    chart_type: str = Field(default="bar", description="bar | line | table")
    x_col: str = Field(default="", description="Tên cột trục X để vẽ biểu đồ")
    y_col: str = Field(default="", description="Tên cột trục Y để vẽ biểu đồ")
    explanation: str = Field(default="", description="Giải thích ngắn cách lấy số liệu")


class AgentState(TypedDict, total=False):
    user_query: str
    selected_metric: str | None
    conversation_history: list[dict[str, str]]
    is_blocked: bool
    block_reason: str

    # HITL (Hỏi lại khi KPI mơ hồ)
    needs_clarification: bool
    clarification_question: str
    clarification_options: list[dict]

    # Metric & SQL Pipeline
    matched_metrics: list[dict]
    intent: str
    generated_sql: str
    safe_sql: str
    referenced_tables: list[str]
    estimated_rows: int

    # Execution & Self-Healing
    retry_count: int
    last_error: str
    query_result: list[dict[str, Any]]
    latency_ms: float

    # Output cho UI & Audit Card
    chart_config: dict[str, str]
    insight_summary: str
    trace_steps: list[str]
