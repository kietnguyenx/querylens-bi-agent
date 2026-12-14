# src/config.py
from pathlib import Path
from functools import lru_cache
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
    vllm_base_url: str = "http://localhost:8001/v1"
    vllm_model_name: str = "querylens-qwen2.5-coder-7b"

    duckdb_memory_limit: str = "2GB"
    query_timeout_sec: int = 3
    default_sql_limit: int = 100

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
    with open(CONFIGS_DIR / "schema_policy.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


@lru_cache
def load_metrics_registry() -> dict:
    with open(CONFIGS_DIR / "metrics_registry.yaml", "r", encoding="utf-8") as f:
        return yaml.safe_load(f)