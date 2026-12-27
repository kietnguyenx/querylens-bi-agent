# src/agents/state.py
from typing import Any, TypedDict

from pydantic import BaseModel, Field, field_validator


class SQLPlanOutput(BaseModel):
    """Ép kiểu đầu ra có cấu trúc khi LLM sinh SQL (tự ép null -> chuỗi rỗng cho truy vấn scalar)."""
    intent: str = Field(description="normal_sql | driver_analysis")
    sql: str = Field(description="Câu lệnh SELECT DuckDB hợp lệ")
    chart_type: str = Field(default="bar", description="bar | line | table")
    x_col: str = Field(default="", description="Tên cột trục X để vẽ biểu đồ")
    y_col: str = Field(default="", description="Tên cột trục Y để vẽ biểu đồ")
    explanation: str = Field(default="", description="Giải thích ngắn cách lấy số liệu")

    @field_validator("chart_type", "x_col", "y_col", "explanation", mode="before")
    @classmethod
    def _coerce_none_to_str(cls, v: Any) -> str:
        return "" if v is None else str(v)


class AgentState(TypedDict, total=False):
    user_query: str
    selected_metric: str | None
    conversation_history: list[dict[str, str]]
    is_blocked: bool
    block_reason: str

    # HITL (Hỏi lại khi KPI mơ hồ hoặc truy vấn vượt ngưỡng cảnh báo mềm Cost-Gate)
    needs_clarification: bool
    clarification_question: str
    clarification_options: list[dict]
    cost_approved: bool
    needs_cost_approval: bool
    cost_approval_message: str
    enable_market_search: bool

    # Metric & SQL Pipeline
    matched_metrics: list[dict]
    intent: str
    generated_sql: str
    safe_sql: str
    referenced_tables: list[str]
    estimated_rows: int

    # Execution & Self-Healing
    max_retries: int
    retry_count: int
    last_error: str
    query_result: list[dict[str, Any]]
    latency_ms: float

    # Output cho UI, Audit Card & Executive Strategy Brief (v2.0)
    chart_config: dict[str, str]
    insight_summary: str
    python_playbooks: dict[str, Any]
    strategy_brief: dict[str, Any]
    trace_steps: list[str]
    turn_memory: list[dict[str, str]]
