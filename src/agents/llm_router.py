# src/agents/llm_router.py
"""
Hybrid Model Gateway (A/B Routing + Exponential Backoff Retry + Auto-Fallback + Telemetry + Langfuse).
- Hỗ trợ 3 backend: Gemini Cloud API, OpenRouter API, và Qwen2.5-Coder-7B (vLLM On-Premise).
- Sử dụng mutable telemetry box trong ContextVar để truyền chính xác token/cost vượt qua ranh giới
  copied Context của LangGraph mà vẫn cô lập hoàn toàn giữa các HTTP request đồng thời.
"""
import random
import re
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass

from google import genai
from openai import OpenAI

from src.config import get_settings
from src.observability.tracing import log_llm_generation

# Giá tham khảo USD / 1M tokens (input, output) để tính Cost vs. Quality trade-off
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.075, 0.30),
    "gemini-2.5-flash": (0.15, 0.60),
    "huggingface-router": (0.08, 0.25),
    "openrouter-free": (0.0, 0.0),
    "vllm-local": (0.02, 0.02),
}

_TRANSIENT_MARKERS = ("503", "429", "unavailable", "resource_exhausted", "overloaded", "timeout", "timed out")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)


@dataclass
class LLMCallTelemetry:
    provider: str = "gemini"
    model: str = "gemini-3.5-flash-lite"
    provider_label: str = "Gemini 3.5 Flash-Lite"
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    fallback_used: bool = False
    prompt_version: str = "v1.3.0"

    def to_dict(self) -> dict:
        return asdict(self)


# ContextVar theo từng request: dùng list mutable cho telemetry để giữ dữ liệu xuyên qua LangGraph copied context
current_llm_provider: ContextVar[str | None] = ContextVar("current_llm_provider", default=None)
request_telemetry_box: ContextVar[list[LLMCallTelemetry] | None] = ContextVar("request_telemetry_box", default=None)
last_used_provider: ContextVar[str] = ContextVar("last_used_provider", default="Gemini 3.5 Flash-Lite")
last_call_telemetry: ContextVar[LLMCallTelemetry | None] = ContextVar("last_call_telemetry", default=None)


def estimate_cost_usd(pricing_key: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_PER_1M.get(pricing_key, (0.10, 0.30))
    cost = (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0
    return round(cost, 6)


def _approx_tokens(text: str) -> int:
    return max(1, len(text or "") // 4)


def _is_transient_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(m in msg for m in _TRANSIENT_MARKERS)


def aggregate_telemetry(items: list[LLMCallTelemetry] | None) -> LLMCallTelemetry | None:
    """Tổng hợp toàn bộ token/cost/latency của 1 request (gồm cả các lượt Self-Healing)."""
    if not items:
        return None
    last = items[-1]
    return LLMCallTelemetry(
        provider=last.provider,
        model=last.model,
        provider_label=last.provider_label,
        input_tokens=sum(x.input_tokens for x in items),
        output_tokens=sum(x.output_tokens for x in items),
        cost_usd=round(sum(x.cost_usd for x in items), 6),
        latency_ms=round(sum(x.latency_ms for x in items), 1),
        fallback_used=any(x.fallback_used for x in items),
        prompt_version=last.prompt_version,
    )


def choose_ab_provider(override: str | None = None) -> str:
    """
    Quyết định provider thực thi:
    1. Nếu request/UI chỉ định tường minh (`override`) -> ưu tiên tuyệt đối.
    2. Nếu bật `AB_ROUTING_ENABLED=true` -> chia lưu lượng ngẫu nhiên giữa `vllm` và `cloud`.
    3. Ngược lại dùng `LLM_PROVIDER` mặc định trong `.env`.
    """
    settings = get_settings()
    if override and override.strip():
        return override.lower().strip()
    if settings.ab_routing_enabled:
        pct = max(0, min(100, int(settings.ab_vllm_traffic_pct)))
        return "vllm" if random.randint(1, 100) <= pct else "cloud"
    return (settings.llm_provider or "cloud").lower().strip()


def _record_telemetry(
    provider: str,
    model: str,
    provider_label: str,
    pricing_key: str,
    prompt: str,
    output: str,
    in_tok: int | None,
    out_tok: int | None,
    latency_ms: float,
    fallback_used: bool = False,
    prompt_version: str = "v1.3.0",
) -> None:
    itok = int(in_tok) if in_tok is not None else _approx_tokens(prompt)
    otok = int(out_tok) if out_tok is not None else _approx_tokens(output)
    cost = estimate_cost_usd(pricing_key, itok, otok)
    telem = LLMCallTelemetry(
        provider=provider,
        model=model,
        provider_label=provider_label,
        input_tokens=itok,
        output_tokens=otok,
        cost_usd=cost,
        latency_ms=round(latency_ms, 1),
        fallback_used=fallback_used,
        prompt_version=prompt_version,
    )
    last_used_provider.set(provider_label)
    last_call_telemetry.set(telem)
    box = request_telemetry_box.get()
    if box is not None:
        box.append(telem)

    log_llm_generation(
        name="querylens.sql_generation",
        model=model,
        provider=provider,
        input_text=prompt,
        output_text=output,
        input_tokens=itok,
        output_tokens=otok,
        cost_usd=cost,
        latency_ms=telem.latency_ms,
        prompt_version=prompt_version,
        metadata={"fallback_used": fallback_used},
    )


def _call_gemini(
    prompt: str,
    system_prompt: str,
    json_mode: bool,
    api_key: str,
    max_retries: int = 2,
) -> str:
    if not api_key:
        raise RuntimeError("Thiếu GEMINI_API_KEY trong file .env.")
    client = genai.Client(api_key=api_key)
    full_prompt = f"{system_prompt}\n\n{prompt}".strip() if system_prompt else prompt
    config = {"response_mime_type": "application/json"} if json_mode else None

    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        t0 = time.perf_counter()
        try:
            resp = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=full_prompt,
                config=config,
            )
            ms = (time.perf_counter() - t0) * 1000
            text = (resp.text or "").strip()

            usage = getattr(resp, "usage_metadata", None)
            in_tok = getattr(usage, "prompt_token_count", None) if usage else None
            out_tok = getattr(usage, "candidates_token_count", None) if usage else None

            _record_telemetry(
                provider="gemini",
                model="gemini-3.5-flash-lite",
                provider_label="Gemini 3.5 Flash-Lite",
                pricing_key="gemini-3.5-flash-lite",
                prompt=full_prompt,
                output=text,
                in_tok=in_tok,
                out_tok=out_tok,
                latency_ms=ms,
            )
            return text
        except Exception as exc:
            last_err = exc
            if attempt < max_retries and _is_transient_error(exc):
                time.sleep(1.0 * (2**attempt))
                continue
            raise

    assert last_err is not None
    raise last_err


def _call_openai_compat(
    prompt: str,
    system_prompt: str,
    json_mode: bool,
    base_url: str,
    api_key: str,
    model_name: str,
    provider_label: str,
    provider_key: str,
    pricing_key: str,
    fallback_used: bool = False,
    extra_headers: dict | None = None,
) -> str:
    """Dùng chung cho cả vLLM local và OpenRouter (đều chuẩn OpenAI SDK)."""
    client = OpenAI(base_url=base_url, api_key=api_key, default_headers=extra_headers or {})
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    kwargs: dict = {
        "model": model_name,
        "messages": messages,
        "temperature": 0.0,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    t0 = time.perf_counter()
    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception as exc:
        # Một số provider trên HF Inference Router không hỗ trợ response_format=json_object -> tự thử lại không ép flag
        if json_mode and "response_format" in str(exc).lower():
            kwargs.pop("response_format", None)
            resp = client.chat.completions.create(**kwargs)
        else:
            raise
    ms = (time.perf_counter() - t0) * 1000
    raw_text = (resp.choices[0].message.content or "").strip()
    # Loại bỏ khối <think>...</think> của các model Reasoning (DeepSeek-R1 / Qwen3) để parse JSON sạch 100%
    text = _THINK_BLOCK_RE.sub("", raw_text).strip()

    usage = getattr(resp, "usage", None)
    in_tok = getattr(usage, "prompt_tokens", None) if usage else None
    out_tok = getattr(usage, "completion_tokens", None) if usage else None

    _record_telemetry(
        provider=provider_key,
        model=model_name,
        provider_label=provider_label,
        pricing_key=pricing_key,
        prompt=f"{system_prompt}\n{prompt}",
        output=text,
        in_tok=in_tok,
        out_tok=out_tok,
        latency_ms=ms,
        fallback_used=fallback_used,
    )
    return text


def call_llm(prompt: str, system_prompt: str = "", json_mode: bool = False) -> str:
    """Hybrid Model Gateway: A/B Routing + Exponential Backoff Retry + Auto-Fallback + Telemetry."""
    settings = get_settings()
    provider = choose_ab_provider(current_llm_provider.get())

    # 1. Chế độ vLLM On-Premise
    if provider == "vllm":
        try:
            return _call_openai_compat(
                prompt=prompt,
                system_prompt=system_prompt,
                json_mode=json_mode,
                base_url=settings.vllm_base_url,
                api_key="EMPTY",
                model_name=settings.vllm_model_name,
                provider_label=f"vLLM ({settings.vllm_model_name})",
                provider_key="vllm",
                pricing_key="vllm-local",
            )
        except Exception as vllm_err:
            if settings.ab_routing_enabled and settings.gemini_api_key:
                return _call_gemini(prompt, system_prompt, json_mode, settings.gemini_api_key)
            raise vllm_err

    # 2. Chế độ chọn thẳng Hugging Face Inference Router (Open-Weight: Qwen3-Coder / DeepSeek-R1)
    if provider in ("huggingface", "hf"):
        if not settings.hf_token:
            raise RuntimeError(
                "Thiếu HF_TOKEN trong file .env. Tạo Fine-grained Token (bật quyền Inference Providers) tại huggingface.co/settings/tokens."
            )
        return _call_openai_compat(
            prompt=prompt,
            system_prompt=system_prompt,
            json_mode=json_mode,
            base_url=settings.hf_router_base_url,
            api_key=settings.hf_token,
            model_name=settings.hf_router_model_name,
            provider_label=f"HF Router ({settings.hf_router_model_name})",
            provider_key="huggingface",
            pricing_key="huggingface-router",
        )

    # 3. Chế độ chọn thẳng OpenRouter trên Dropdown
    if provider == "openrouter":
        if not settings.openrouter_api_key:
            raise RuntimeError("Thiếu OPENROUTER_API_KEY trong file .env.")
        return _call_openai_compat(
            prompt=prompt,
            system_prompt=system_prompt,
            json_mode=json_mode,
            base_url=settings.openrouter_base_url,
            api_key=settings.openrouter_api_key,
            model_name=settings.openrouter_model_name,
            provider_label=f"OpenRouter ({settings.openrouter_model_name})",
            provider_key="openrouter",
            pricing_key="openrouter-free",
            extra_headers={"HTTP-Referer": "https://querylens.local", "X-Title": "QueryLens"},
        )

    # 4. Mặc định: Gemini 3.5 Flash-Lite -> Auto-Fallback chuỗi 3 tầng: HF Router (Qwen3-Coder) -> OpenRouter
    try:
        return _call_gemini(prompt, system_prompt, json_mode, settings.gemini_api_key)
    except Exception as gemini_err:
        if settings.hf_token:
            try:
                return _call_openai_compat(
                    prompt=prompt,
                    system_prompt=system_prompt,
                    json_mode=json_mode,
                    base_url=settings.hf_router_base_url,
                    api_key=settings.hf_token,
                    model_name=settings.hf_router_model_name,
                    provider_label=f"HF Fallback ({settings.hf_router_model_name})",
                    provider_key="huggingface",
                    pricing_key="huggingface-router",
                    fallback_used=True,
                )
            except Exception:
                pass
        if settings.openrouter_api_key:
            return _call_openai_compat(
                prompt=prompt,
                system_prompt=system_prompt,
                json_mode=json_mode,
                base_url=settings.openrouter_base_url,
                api_key=settings.openrouter_api_key,
                model_name=settings.openrouter_model_name,
                provider_label=f"OpenRouter Fallback ({settings.openrouter_model_name})",
                provider_key="openrouter",
                pricing_key="openrouter-free",
                fallback_used=True,
                extra_headers={"HTTP-Referer": "https://querylens.local", "X-Title": "QueryLens"},
            )
        raise gemini_err
