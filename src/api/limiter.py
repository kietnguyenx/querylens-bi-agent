# src/api/limiter.py
"""
QueryLens — Rate Limiting Configuration (slowapi).
Bảo vệ các endpoint tốn quota LLM (`/api/query`, `/api/query/stream`) khỏi spam/DoS
khi triển khai Public Live Demo phía sau Reverse Proxy (Cloudflare / Render / HF Spaces).
"""
import os

from fastapi import Request
from slowapi import Limiter


def get_real_client_ip(request: Request) -> str:
    """Lấy IP thực của client an toàn phía sau Reverse Proxy (chống giả mạo X-Forwarded-For)."""
    cf_ip = request.headers.get("CF-Connecting-IP", "").strip()
    if cf_ip:
        return cf_ip
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return request.client.host if request.client else "127.0.0.1"


_ENABLED = os.getenv("RATE_LIMIT_ENABLED", "true").lower() != "false"
limiter = Limiter(key_func=get_real_client_ip, enabled=_ENABLED)
