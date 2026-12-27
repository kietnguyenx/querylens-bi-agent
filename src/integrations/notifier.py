# src/integrations/notifier.py
"""
External Delivery Integrations (Telegram Bot & Slack / Microsoft Teams Webhook).
Cho phép đẩy trực tiếp Executive Memo & Cảnh báo bất thường từ QueryLens tới kênh chat của Sếp / Team Marketing.
"""
from typing import Any

import httpx

from src.config import get_settings


def get_integration_status() -> dict[str, bool]:
    s = get_settings()
    return {
        "telegram_configured": bool(s.telegram_bot_token and s.telegram_chat_id),
        "slack_configured": bool(s.slack_webhook_url),
    }


def format_executive_alert_text(
    query: str,
    dataset: str,
    insight_summary: str,
    strategy_brief: dict[str, Any] | None = None,
    playbooks: dict[str, Any] | None = None,
    latency_ms: float = 0.0,
) -> str:
    brief = strategy_brief or {}
    pb = playbooks or {}
    lines = [
        "📊 *QueryLens Executive Brief*",
        f"• *Câu hỏi:* {query}",
        f"• *Nguồn dữ liệu:* `{dataset}` ({latency_ms} ms)",
        "",
        f"🎯 *Kết luận:* {brief.get('executive_headline') or insight_summary or 'Đã hoàn tất phân tích.'}",
    ]

    pb_notes: list[str] = []
    if pb.get("pareto"):
        p = pb["pareto"]
        pb_notes.append(f"Pareto: Top {p['top_20_pct_count']} nhóm = {p['top_20_pct_share']}%")
    if pb.get("anomalies", {}).get("anomalies_found"):
        pb_notes.append(f"Z-Score: {pb['anomalies']['anomalies_found']} điểm bất thường")
    if pb.get("forecast"):
        f = pb["forecast"]
        arrow = "📈" if f["direction"] == "up" else ("📉" if f["direction"] == "down" else "➡️")
        pb_notes.append(f"{arrow} Dự báo: {f['growth_per_period_pct']}%/kỳ (R²={f['r2']})")
    if pb_notes:
        lines.append("• *Định lượng Python:* " + " | ".join(pb_notes))

    findings = brief.get("key_findings") or []
    if findings:
        lines.append("\n🔍 *Phát hiện chính:*")
        for f in findings[:3]:
            lines.append(f"  - {f}")

    strats = brief.get("marketing_strategies") or []
    if strats:
        lines.append("\n🚀 *Phương án hành động:*")
        for i, st in enumerate(strats[:3], 1):
            lines.append(
                f"  {i}. [{st.get('priority', 'High')}] {st.get('title', '')} "
                f"({st.get('channel', '')}): {st.get('action', '')}"
            )

    return "\n".join(lines)


def send_report_notification(
    channel: str,
    query: str,
    dataset: str,
    insight_summary: str,
    strategy_brief: dict[str, Any] | None = None,
    playbooks: dict[str, Any] | None = None,
    latency_ms: float = 0.0,
) -> dict[str, Any]:
    ch = (channel or "").lower().strip()
    if ch not in {"telegram", "slack"}:
        raise ValueError("Kênh gửi chỉ hỗ trợ 'telegram' hoặc 'slack'.")

    settings = get_settings()
    text = format_executive_alert_text(
        query=query,
        dataset=dataset,
        insight_summary=insight_summary,
        strategy_brief=strategy_brief,
        playbooks=playbooks,
        latency_ms=latency_ms,
    )

    if ch == "telegram":
        if not settings.telegram_bot_token or not settings.telegram_chat_id:
            raise ValueError(
                "Chưa cấu hình TELEGRAM_BOT_TOKEN và TELEGRAM_CHAT_ID trong file .env. "
                "Hãy tạo Bot qua @BotFather rồi điền vào .env và khởi động lại server."
            )
        url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
        resp = httpx.post(
            url,
            json={
                "chat_id": settings.telegram_chat_id,
                "text": text,
                "parse_mode": "Markdown",
            },
            timeout=10.0,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Telegram API lỗi ({resp.status_code}): {resp.text[:200]}")
        return {"ok": True, "channel": "telegram", "message": "Đã gửi báo cáo lên Telegram thành công!"}

    if not settings.slack_webhook_url:
        raise ValueError(
            "Chưa cấu hình SLACK_WEBHOOK_URL trong file .env. "
            "Hãy tạo Incoming Webhook (Slack hoặc Microsoft Teams) rồi dán vào .env."
        )
    resp = httpx.post(settings.slack_webhook_url, json={"text": text}, timeout=10.0)
    if resp.status_code not in (200, 201, 204):
        raise RuntimeError(f"Webhook lỗi ({resp.status_code}): {resp.text[:200]}")
    return {"ok": True, "channel": "slack", "message": "Đã gửi báo cáo lên Slack / Webhook thành công!"}
