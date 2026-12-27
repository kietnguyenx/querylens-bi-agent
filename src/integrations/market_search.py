# src/integrations/market_search.py
"""
Market Context Web Search Grounding (3-Tier Fallback):
1. Gemini Google Search Grounding (native `google_search` tool qua `GEMINI_API_KEY`).
2. Tavily Search API (`TAVILY_API_KEY` — 1,000 lượt miễn phí/tháng, trả về trích dẫn URL thật).
3. Gemini Macro/Seasonal Fallback (khi dùng Gemini Free Tier chưa bật quota Search Tool).
Tự động no-op khi offline hoặc thiếu key — không bao giờ làm gián đoạn luồng BI chính.
"""
from typing import Any

import httpx
from google import genai
from google.genai import types

from src.config import get_settings


def _search_via_tavily(query: str, api_key: str, max_sources: int = 4) -> dict[str, Any] | None:
    try:
        resp = httpx.post(
            "https://api.tavily.com/search",
            json={
                "api_key": api_key,
                "query": query,
                "search_depth": "basic",
                "include_answer": True,
                "max_results": max_sources,
            },
            timeout=10.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        summary = (data.get("answer") or "").strip()
        sources = [
            {
                "title": str(r.get("title") or r.get("url") or "")[:90],
                "uri": str(r.get("url") or "").strip(),
            }
            for r in (data.get("results") or [])[:max_sources]
            if r.get("url")
        ]
        if not summary and sources:
            snippets = [str(r.get("content") or "")[:160] for r in (data.get("results") or [])[:2]]
            summary = " ".join(s for s in snippets if s).strip()
        if not summary and not sources:
            return None
        return {"mode": "tavily_web", "summary": summary, "queries": [query], "sources": sources}
    except Exception:
        return None


def search_market_context(
    user_query: str,
    insight_summary: str = "",
    playbooks: dict[str, Any] | None = None,
    max_sources: int = 4,
) -> dict[str, Any] | None:
    """
    Lấy bối cảnh thị trường bên ngoài kèm trích dẫn URL nguồn (Google Search -> Tavily -> Macro Fallback).
    """
    settings = get_settings()
    api_key = (settings.gemini_api_key or "").strip()
    tavily_key = (settings.tavily_api_key or "").strip()

    pb = playbooks or {}
    pb_hints: list[str] = []
    if pb.get("anomalies", {}).get("anomalies"):
        top_a = pb["anomalies"]["anomalies"][0]
        pb_hints.append(f"Biến động bất thường kỳ {top_a.get('period')} ({top_a.get('pct_vs_mean')}% so với TB)")
    if pb.get("pareto", {}).get("top_segments"):
        leader = pb["pareto"]["top_segments"][0]
        pb_hints.append(f"Nhóm dẫn đầu: {leader.get('segment')} ({leader.get('share_pct')}%)")

    hint_line = f"Tín hiệu nội bộ: {'; '.join(pb_hints)}." if pb_hints else ""
    prompt = (
        f"Bạn là chuyên gia nghiên cứu thị trường & thương mại điện tử.\n"
        f"Câu hỏi phân tích: {user_query}\n"
        f"Tóm tắt nội bộ: {insight_summary}\n"
        f"{hint_line}\n\n"
        "Hãy tóm tắt ngắn gọn (2-3 gạch đầu dòng tiếng Việt, tối đa 90 từ) các yếu tố thị trường, "
        "mùa vụ hoặc benchmark ngành bên ngoài giúp giải thích hoặc bổ trợ cho chiến lược kinh doanh/marketing trên."
    )

    # Tầng 1: Gemini Native Google Search Grounding
    if api_key and "your_" not in api_key:
        try:
            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                    temperature=0.2,
                ),
            )
            summary = (resp.text or "").strip()
            sources: list[dict[str, str]] = []
            seen_uris: set[str] = set()
            web_queries: list[str] = []

            candidates = getattr(resp, "candidates", None) or []
            if candidates:
                meta = getattr(candidates[0], "grounding_metadata", None)
                if meta is not None:
                    web_queries = list(getattr(meta, "web_search_queries", None) or [])
                    for chunk in getattr(meta, "grounding_chunks", None) or []:
                        web = getattr(chunk, "web", None)
                        if web is None:
                            continue
                        uri = (getattr(web, "uri", None) or "").strip()
                        title = (getattr(web, "title", None) or getattr(web, "domain", None) or uri).strip()
                        if uri and uri not in seen_uris:
                            seen_uris.add(uri)
                            sources.append({"title": title[:90], "uri": uri})
                            if len(sources) >= max_sources:
                                break

            if summary or sources:
                return {
                    "mode": "google_search",
                    "summary": summary,
                    "queries": web_queries[:3],
                    "sources": sources,
                }
        except Exception:
            pass

    # Tầng 2: Tavily Real-Time Web Search API (nếu có TAVILY_API_KEY)
    if tavily_key:
        tav = _search_via_tavily(f"{user_query} e-commerce marketing benchmark", tavily_key, max_sources=max_sources)
        if tav is not None:
            return tav

    # Tầng 3: Gemini Macro/Seasonal Context Fallback (luôn hoạt động trên Free Tier)
    if api_key and "your_" not in api_key:
        try:
            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2),
            )
            summary = (resp.text or "").strip()
            if summary:
                return {
                    "mode": "macro_context_fallback",
                    "summary": summary,
                    "queries": [],
                    "sources": [],
                }
        except Exception:
            pass

    return None
