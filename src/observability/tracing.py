# src/observability/tracing.py
"""
Langfuse Observability & Tracing Wrapper (Graceful No-Op when keys are unset).
Tương thích cả Langfuse SDK v2 và v3, gắn trực tiếp CallbackHandler vào LangGraph invoke()
và ghi nhận đầy đủ metadata (model_name, provider, tokens, cost_usd, retry_count, prompt_version).
"""
from typing import Any

from src.config import get_settings


def is_langfuse_enabled() -> bool:
    settings = get_settings()
    return bool(settings.langfuse_public_key and settings.langfuse_secret_key)


def build_langfuse_callback(
    session_id: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> Any | None:
    """Trả về Langfuse CallbackHandler cho LangGraph config={'callbacks': [...]}, hoặc None nếu chưa cấu hình."""
    if not is_langfuse_enabled():
        return None

    settings = get_settings()
    # Hỗ trợ cả Langfuse v3 (langfuse.langchain) và v2 (langfuse.callback)
    handler_cls = None
    for mod_path in ("langfuse.langchain", "langfuse.callback"):
        try:
            mod = __import__(mod_path, fromlist=["CallbackHandler"])
            handler_cls = getattr(mod, "CallbackHandler", None)
            if handler_cls is not None:
                break
        except Exception:
            continue

    if handler_cls is None:
        return None

    try:
        return handler_cls(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
            session_id=session_id,
            tags=tags or ["querylens", "langgraph"],
            metadata=metadata or {},
        )
    except TypeError:
        # Langfuse v3 CallbackHandler đọc env LANGFUSE_* tự động
        try:
            return handler_cls()
        except Exception:
            return None
    except Exception:
        return None


def log_llm_generation(
    name: str,
    model: str,
    provider: str,
    input_text: str,
    output_text: str,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
    latency_ms: float,
    prompt_version: str = "v1.2.0",
    metadata: dict[str, Any] | None = None,
) -> None:
    """Ghi nhận generation span chi tiết lên Langfuse khi đã cấu hình khóa (không làm lỗi flow chính)."""
    if not is_langfuse_enabled():
        return

    settings = get_settings()
    try:
        from langfuse import Langfuse

        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
        )
        meta = {
            "provider": provider,
            "prompt_version": prompt_version,
            "latency_ms": latency_ms,
            "cost_usd": cost_usd,
            **(metadata or {}),
        }
        if hasattr(client, "trace"):
            trace = client.trace(name=name, metadata=meta, tags=["querylens", provider])
            trace.generation(
                name=f"{name}.llm",
                model=model,
                input=input_text[:4000],
                output=output_text[:4000],
                usage={"input": input_tokens, "output": output_tokens, "total": input_tokens + output_tokens},
                metadata=meta,
            )
            client.flush()
    except Exception:
        # Observability không bao giờ được làm crash luồng truy vấn chính
        pass
