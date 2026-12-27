# src/agents/strategy_agent.py
"""
Grounded Marketing & Executive Strategy Agent (QueryLens v2.0).
Nhận kết quả SQL thật + kết quả tính toán định lượng từ Python Playbooks (Pareto / Anomaly / RFM),
tổng hợp thành bản khuyến nghị chiến lược chuẩn tư vấn cho DA/BA, Marketing & Ban Giám Đốc.
"""
import json
from typing import Any

from pydantic import BaseModel, Field

from src.agents.llm_router import call_llm
from src.context.kb_store import retrieve_business_context


class MarketingInitiative(BaseModel):
    title: str = Field(description="Tên phương án chiến lược ngắn gọn")
    target_segment: str = Field(description="Nhóm khách hàng / danh mục / khu vực mục tiêu")
    channel: str = Field(description="Kênh triển khai (CRM, Ads, Pricing, Ops, Retention...)")
    action: str = Field(description="Hành động cụ thể có thể thực thi ngay")
    expected_impact: str = Field(description="Tác động kỳ vọng gắn với số liệu thực tế")
    priority: str = Field(default="High", description="High | Medium")


class StrategyBrief(BaseModel):
    executive_headline: str = Field(description="Kết luận quản trị 1 dòng cho lãnh đạo")
    key_findings: list[str] = Field(default_factory=list, description="2-3 phát hiện gắn chặt con số thật")
    marketing_strategies: list[MarketingInitiative] = Field(
        default_factory=list, description="2-3 phương án chiến lược marketing/vận hành cụ thể"
    )
    python_playbooks: dict[str, Any] = Field(default_factory=dict)
    market_context: dict[str, Any] | None = Field(default=None)


STRATEGY_SYSTEM_PROMPT = """Bạn là Principal Growth Strategist & BI Advisor hỗ trợ đội ngũ DA/BA, Marketing và Ban Giám Đốc.
Quy tắc BẮT BUỘC:
1. CHỈ sử dụng các con số có thật trong DATA_SAMPLE và PYTHON_PLAYBOOKS được cung cấp. Tuyệt đối KHÔNG bịa số liệu mới.
2. Đưa ra phương án Marketing / Kinh doanh / Vận hành sắc bén, thực thi được ngay (rõ nhóm mục tiêu, kênh, hành động, tác động).
3. Trả về đúng JSON theo schema:
{
  "executive_headline": "...",
  "key_findings": ["...", "..."],
  "marketing_strategies": [
    {
      "title": "...",
      "target_segment": "...",
      "channel": "...",
      "action": "...",
      "expected_impact": "...",
      "priority": "High"
    }
  ]
}"""


def _build_deterministic_fallback_brief(
    user_query: str,
    rows: list[dict[str, Any]],
    insight_summary: str,
    playbooks: dict[str, Any],
    market_context: dict[str, Any] | None = None,
) -> StrategyBrief:
    """Sinh Strategy Brief grounded 100% từ Python Playbooks khi LLM không khả dụng / offline test."""
    findings: list[str] = []
    strategies: list[MarketingInitiative] = []

    pareto = playbooks.get("pareto")
    if pareto and pareto.get("top_segments"):
        leader = pareto["top_segments"][0]
        findings.append(
            f"Tập trung Pareto: Top {pareto['top_20_pct_count']}/{pareto['total_segments']} nhóm chiếm "
            f"{pareto['top_20_pct_share']}% tổng {pareto['metric']}; dẫn đầu là '{leader['segment']}' ({leader['share_pct']}%)."
        )
        strategies.append(
            MarketingInitiative(
                title=f"Tập trung ngân sách mở rộng nhóm dẫn đầu '{leader['segment']}'",
                target_segment=leader["segment"],
                channel="Paid Performance & Cross-Sell Bundle",
                action=f"Tăng phân bổ ngân sách chuyển đổi và tạo combo bán kèm xoay quanh nhóm '{leader['segment']}' (hiện đóng góp {leader['share_pct']}%).",
                expected_impact="Tối ưu ROAS bằng cách dồn nguồn lực vào phân khúc đã chứng minh lực mua mạnh nhất.",
                priority="High",
            )
        )

    anom = playbooks.get("anomalies")
    if anom and anom.get("anomalies"):
        top_a = anom["anomalies"][0]
        direction_vi = "tăng đột biến" if top_a["direction"] == "spike" else "sụt giảm bất thường"
        findings.append(
            f"Phát hiện bất thường Z-Score ({top_a['z_score']}): Kỳ {top_a['period']} {direction_vi} "
            f"{top_a['pct_vs_mean']}% so với trung bình ({anom['mean']:,})."
        )
        strategies.append(
            MarketingInitiative(
                title=f"Chiến dịch kích cầu / rà soát ngay điểm biến động kỳ {top_a['period']}",
                target_segment=f"Kỳ {top_a['period']}",
                channel="CRM Retention & Ops Audit",
                action="Rà soát tồn kho, SLA giao vận và tung ưu đãi giữ chân khách bị ảnh hưởng tại giai đoạn biến động mạnh.",
                expected_impact="Chặn đà sụt giảm và ổn định doanh thu về trên đường trung bình kỳ.",
                priority="High",
            )
        )

    rfm = playbooks.get("rfm")
    if rfm and rfm.get("segments"):
        top_rfm = rfm["segments"][0]
        findings.append(
            f"Phân khúc RFM ({rfm['total_customers']:,} khách): Nhóm '{top_rfm['segment']}' chiếm {top_rfm['revenue_share_pct']}% doanh thu."
        )
        strategies.append(
            MarketingInitiative(
                title="Kích hoạt chiến dịch giữ chân theo tầng RFM (VIP & At-Risk)",
                target_segment="Champions & At-Risk",
                channel="Email / Zalo OA / Voucher cá nhân hóa",
                action="Tặng quyền lợi VIP cho nhóm Champions và gửi voucher kích hoạt lại có thời hạn cho nhóm At-Risk.",
                expected_impact="Nâng tỷ lệ mua lại (Repeat Rate) và bảo vệ biên doanh thu cốt lõi.",
                priority="High",
            )
        )

    fc = playbooks.get("forecast")
    if fc and fc.get("next_periods_forecast"):
        trend_vi = "tăng" if fc["direction"] == "up" else ("giảm" if fc["direction"] == "down" else "đi ngang")
        next_v = fc["next_periods_forecast"][0]
        findings.append(
            f"Dự báo xu hướng (OLS R²={fc['r2']}): {fc['metric']} đang {trend_vi} {fc['growth_per_period_pct']}%/kỳ, "
            f"kỳ tiếp theo ước đạt {next_v:,.2f}."
        )
        if fc["direction"] == "down":
            strategies.append(
                MarketingInitiative(
                    title="Chặn đà suy giảm dự báo kỳ tới bằng chiến dịch kích cầu sớm",
                    target_segment="Nhóm khách hàng đang giảm tần suất mua",
                    channel="Remarketing & Flash Promotion",
                    action=f"Xu hướng hiện đang giảm {fc['growth_per_period_pct']}%/kỳ; kích hoạt gói ưu đãi chuyển đổi trước khi chạm mốc {next_v:,.0f}.",
                    expected_impact="Đảo chiều độ dốc tăng trưởng trong 1-2 kỳ kế tiếp.",
                    priority="High",
                )
            )

    biz_ctx = retrieve_business_context(user_query, top_k=2)
    if biz_ctx:
        findings.append(f"Đối chiếu bối cảnh doanh nghiệp [{biz_ctx[0]['title']}]: {biz_ctx[0]['snippet'][:140]}")

    what_if = playbooks.get("what_if")
    if what_if and what_if.get("scenarios"):
        sc0 = what_if["scenarios"][0]
        findings.append(
            f"Mô phỏng What-If ({sc0['name']}): Tác động ước tính "
            f"{'+' if sc0['delta_value'] >= 0 else ''}{sc0['delta_value']:,.2f} ({'+' if sc0['delta_pct'] >= 0 else ''}{sc0['delta_pct']}%)."
        )

    if market_context and market_context.get("summary"):
        findings.append(f"Bối cảnh thị trường (Web Grounding): {market_context['summary'][:180]}")

    if not findings:
        findings.append(insight_summary or f"Đã phân tích {len(rows)} bản ghi thực tế phục vụ câu hỏi: '{user_query}'.")
    if not strategies:
        strategies.append(
            MarketingInitiative(
                title="Thiết lập theo dõi KPI định kỳ & thử nghiệm A/B ưu đãi",
                target_segment="Toàn bộ tệp mục tiêu trong báo cáo",
                channel="CRM & Growth Analytics",
                action="Sử dụng bảng số liệu vừa trích xuất làm đường chuẩn (baseline) để chạy A/B test thông điệp/giá trong 2 tuần tới.",
                expected_impact="Đo lường chính xác mức tăng trưởng chuyển đổi theo dữ liệu thực.",
                priority="Medium",
            )
        )

    return StrategyBrief(
        executive_headline=f"Đề xuất hành động dựa trên dữ liệu cho: {user_query}",
        key_findings=findings[:4],
        marketing_strategies=strategies[:3],
        python_playbooks=playbooks,
        market_context=market_context,
    )


def generate_strategy_brief(
    user_query: str,
    rows: list[dict[str, Any]],
    insight_summary: str,
    playbooks: dict[str, Any],
    use_llm: bool = True,
    market_context: dict[str, Any] | None = None,
) -> StrategyBrief:
    """
    Tổng hợp kết luận & phương án Marketing/Quản trị có dẫn chứng từ Python Playbooks,
    Business Context KB và (tùy chọn) Market Context Web Search Grounding.
    """
    if not use_llm:
        return _build_deterministic_fallback_brief(
            user_query, rows, insight_summary, playbooks, market_context=market_context
        )

    biz_ctx = retrieve_business_context(user_query, top_k=3)
    biz_block = (
        "\n\nBỐI CẢNH & MỤC TIÊU DOANH NGHIỆP (BUSINESS CONTEXT KB — BẮT BUỘC ĐỐI CHIẾU):\n"
        + "\n".join(f"- [{c['title']}]: {c['snippet']}" for c in biz_ctx)
        if biz_ctx
        else ""
    )
    mkt_block = (
        f"\n\nBỐI CẢNH THỊ TRƯỜNG BÊN NGOÀI (GOOGLE SEARCH GROUNDING):\n{market_context['summary']}"
        if (market_context and market_context.get("summary"))
        else ""
    )

    sample_rows = rows[:15]
    prompt = (
        f"CÂU HỎI PHÂN TÍCH & CHIẾN LƯỢC: {user_query}\n\n"
        f"TÓM TẮT SQL & DRIVER:\n{insight_summary}\n\n"
        f"KẾT QUẢ PYTHON ANALYTICS PLAYBOOKS (ĐỊNH LƯỢNG CHÍNH XÁC):\n{json.dumps(playbooks, ensure_ascii=False)}\n\n"
        f"MẪU DỮ LIỆU THỰC TẾ (TOP 15 DÒNG):\n{json.dumps(sample_rows, ensure_ascii=False, default=str)}"
        f"{biz_block}{mkt_block}\n\n"
        "Hãy tổng hợp StrategyBrief bằng tiếng Việt sắc bén, ngắn gọn, gắn chặt số liệu, kịch bản What-If và mục tiêu doanh nghiệp ở trên."
    )
    try:
        raw = call_llm(prompt, system_prompt=STRATEGY_SYSTEM_PROMPT, json_mode=True)
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end > start:
            raw = raw[start : end + 1]
        parsed = StrategyBrief.model_validate_json(raw)
        parsed.python_playbooks = playbooks
        parsed.market_context = market_context
        if parsed.marketing_strategies:
            return parsed
    except Exception:
        pass
    return _build_deterministic_fallback_brief(
        user_query, rows, insight_summary, playbooks, market_context=market_context
    )
