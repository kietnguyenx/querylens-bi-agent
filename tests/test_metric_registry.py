# tests/test_metric_registry.py
from src.olap.metric_registry import format_metrics_for_prompt, resolve_metrics


def test_resolve_explicit_metric_aliases():
    res = resolve_metrics("Tính tổng doanh thu thuần theo tháng năm 2018")
    assert res.is_ambiguous is False
    keys = [m["key"] for m in res.matched_metrics]
    assert "net_revenue" in keys

    res_late = resolve_metrics("Tỷ lệ giao hàng trễ trung bình là bao nhiêu?")
    assert res_late.is_ambiguous is False
    assert any(m["key"] == "late_delivery_rate" for m in res_late.matched_metrics)


def test_resolve_ambiguous_revenue_triggers_hitl():
    res = resolve_metrics("Cho tôi xem doanh thu năm 2018")
    assert res.is_ambiguous is True
    assert "Doanh thu thuần" in res.clarification_question
    opt_keys = [o["key"] for o in (res.options or [])]
    assert "net_revenue" in opt_keys
    assert "gross_revenue" in opt_keys


def test_resolve_after_hitl_selection():
    res = resolve_metrics("Cho tôi xem doanh thu năm 2018", selected_metric="gross_revenue")
    assert res.is_ambiguous is False
    assert len(res.matched_metrics) == 1
    assert res.matched_metrics[0]["key"] == "gross_revenue"
    prompt_str = format_metrics_for_prompt(res.matched_metrics)
    assert "SUM(gross_revenue)" in prompt_str
