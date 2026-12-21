# src/olap/metric_registry.py
from dataclasses import dataclass

from src.config import load_metrics_registry


@dataclass
class MetricResolution:
    matched_metrics: list[dict]
    is_ambiguous: bool = False
    clarification_question: str = ""
    options: list[dict] | None = None


def resolve_metrics(user_query: str, selected_metric: str | None = None) -> MetricResolution:
    """Khớp câu hỏi với Metric Registry; phát hiện mơ hồ để kích hoạt HITL."""
    registry = load_metrics_registry()
    metrics = registry.get("metrics", {})
    ambiguity_groups = registry.get("ambiguity_groups", {})
    q_lower = (user_query or "").lower()

    # Nếu người dùng đã bấm chọn qua HITL
    if selected_metric and selected_metric in metrics:
        m = dict(metrics[selected_metric])
        m["key"] = selected_metric
        return MetricResolution(matched_metrics=[m])

    # 1. Tìm các metric khớp rõ ràng theo alias
    matched = []
    for key, info in metrics.items():
        aliases = [a.lower() for a in info.get("aliases", [])]
        if any(alias in q_lower for alias in aliases):
            item = dict(info)
            item["key"] = key
            matched.append(item)

    if matched:
        return MetricResolution(matched_metrics=matched)

    # 2. Nếu chưa khớp rõ ràng, kiểm tra xem có rơi vào nhóm mơ hồ (cần HITL) không
    for group in ambiguity_groups.values():
        triggers = [t.lower() for t in group.get("triggers", [])]
        if any(t in q_lower for t in triggers):
            opts = [
                {"key": opt_key, "display_name": metrics[opt_key]["display_name"]}
                for opt_key in group.get("options", [])
                if opt_key in metrics
            ]
            return MetricResolution(
                matched_metrics=[],
                is_ambiguous=True,
                clarification_question=group["clarification_question"],
                options=opts,
            )

    return MetricResolution(matched_metrics=[])


def format_metrics_for_prompt(matched_metrics: list[dict]) -> str:
    if not matched_metrics:
        return "Không có công thức KPI cố định nào được áp dụng."
    lines = ["CÔNG THỨC KPI CHUẨN BẮT BUỘC DÙNG:"]
    for m in matched_metrics:
        lines.append(
            f"- {m['display_name']}: dùng `{m['formula_sql']}` trên bảng `{m['recommended_table']}` ({m['description']})"
        )
    return "\n".join(lines)
