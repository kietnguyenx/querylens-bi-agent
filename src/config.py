# src/config.py
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIGS_DIR = BASE_DIR / "configs"
DATA_DIR = BASE_DIR / "data"
PARQUET_DETAIL_DIR = DATA_DIR / "parquet" / "detail"
PARQUET_GOLD_DIR = DATA_DIR / "parquet" / "gold"


class Settings(BaseSettings):
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    llm_provider: str = "cloud"  # "cloud" | "vllm"
    gemini_api_key: str = ""
    openai_api_key: str = ""
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model_name: str = "qwen/qwen-2.5-coder-32b-instruct:free"
    hf_token: str = ""
    hf_router_base_url: str = "https://router.huggingface.co/v1"
    hf_router_model_name: str = "Qwen/Qwen3-Coder-30B-A3B-Instruct:fastest"
    vllm_base_url: str = "http://localhost:8001/v1"
    vllm_model_name: str = "querylens-qwen2.5-coder-7b"

    # A/B Routing & Shadow Mode (Model Gateway)
    ab_routing_enabled: bool = False
    ab_vllm_traffic_pct: int = 20  # 0..100 (% lưu lượng đẩy sang vLLM local)

    # LLM Observability (Langfuse — tùy chọn, tự động no-op nếu để trống)
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    # External Alert / Report Delivery (Telegram Bot & Slack/Teams Webhook — tùy chọn)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    slack_webhook_url: str = ""
    # Optional Web Search API (Tavily 1,000 free/mo — fallback khi Gemini Search Grounding bị giới hạn Free Tier)
    tavily_api_key: str = ""

    duckdb_memory_limit: str = "2GB"
    query_timeout_sec: int = 3
    default_sql_limit: int = 100

    # Persistent App State Database (Neon / Supabase PostgreSQL; trống = tự fallback SQLite offline)
    database_url: str = ""
    # Khóa an toàn cho bản Public Live Demo (tắt OpenAPI docs, endpoint nội bộ & kết nối DB nội bộ)
    public_demo_mode: bool = False
    # Khóa quản trị tùy chọn (header X-Admin-Key) để truy cập endpoint chẩn đoán khi chạy production
    admin_api_key: str = ""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def load_schema_policy() -> dict:
    with open(CONFIGS_DIR / "schema_policy.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def load_metrics_registry() -> dict:
    with open(CONFIGS_DIR / "metrics_registry.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)
