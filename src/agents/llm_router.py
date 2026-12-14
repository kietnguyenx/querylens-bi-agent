# src/agents/llm_router.py
from contextvars import ContextVar
from google import genai
from openai import OpenAI
from src.config import get_settings

# Lưu provider theo từng HTTP request (không bị đè giữa nhiều user cùng lúc)
current_llm_provider: ContextVar[str | None] = ContextVar("current_llm_provider", default=None)
last_used_provider: ContextVar[str] = ContextVar("last_used_provider", default="Gemini 2.5 Flash")


def _call_gemini(prompt: str, system_prompt: str, json_mode: bool, api_key: str) -> str:
    if not api_key:
        raise RuntimeError("Thiếu GEMINI_API_KEY trong file .env.")
    client = genai.Client(api_key=api_key)
    full_prompt = f"{system_prompt}\n\n{prompt}".strip() if system_prompt else prompt
    config = {"response_mime_type": "application/json"} if json_mode else None

    resp = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=full_prompt,
        config=config,
    )
    last_used_provider.set("Gemini 3.5 Flash Lite")
    return (resp.text or "").strip()


def _call_openai_compat(
    prompt: str,
    system_prompt: str,
    json_mode: bool,
    base_url: str,
    api_key: str,
    model_name: str,
    provider_label: str,
    extra_headers: dict | None = None,
) -> str:
    """Dùng chung cho cả vLLM local và OpenRouter (đều chuẩn OpenAI SDK)."""
    client = OpenAI(base_url=base_url, api_key=api_key, default_headers=extra_headers or {})
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})

    kwargs = {
        "model": model_name,
        "messages": messages,
        "temperature": 0.0,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    resp = client.chat.completions.create(**kwargs)
    last_used_provider.set(provider_label)
    return (resp.choices[0].message.content or "").strip()


def call_llm(prompt: str, system_prompt: str = "", json_mode: bool = False) -> str:
    """Hybrid LLM Router + Auto-Fallback sang OpenRouter khi Gemini gặp lỗi."""
    settings = get_settings()
    override = current_llm_provider.get()
    provider = (override or settings.llm_provider or "cloud").lower().strip()

    # 1. Chế độ vLLM On-Premise
    if provider == "vllm":
        return _call_openai_compat(
            prompt=prompt,
            system_prompt=system_prompt,
            json_mode=json_mode,
            base_url=settings.vllm_base_url,
            api_key="EMPTY",
            model_name=settings.vllm_model_name,
            provider_label=f"vLLM ({settings.vllm_model_name})",
        )

    # 2. Chế độ chọn thẳng OpenRouter trên Dropdown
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
            extra_headers={"HTTP-Referer": "https://querylens.local", "X-Title": "QueryLens"},
        )

    # 3. Mặc định: Gemini 2.5 Flash -> lỗi (429/Quota/Mạng) thì tự nhảy sang OpenRouter
    try:
        return _call_gemini(prompt, system_prompt, json_mode, settings.gemini_api_key)
    except Exception as gemini_err:
        if settings.openrouter_api_key:
            return _call_openai_compat(
                prompt=prompt,
                system_prompt=system_prompt,
                json_mode=json_mode,
                base_url=settings.openrouter_base_url,
                api_key=settings.openrouter_api_key,
                model_name=settings.openrouter_model_name,
                provider_label=f"OpenRouter Fallback ({settings.openrouter_model_name})",
                extra_headers={"HTTP-Referer": "https://querylens.local", "X-Title": "QueryLens"},
            )
        raise gemini_err