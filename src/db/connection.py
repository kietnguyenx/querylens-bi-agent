# src/db/connection.py
"""
Unified State Database Layer (PostgreSQL-First cho Neon / Supabase + SQLite Fallback cho Offline / CI).
Tự động hỗ trợ Neon Connection Pooler (`-pooler`, PgBouncer Transaction Pooling)
nhờ tắt server-side prepared statements (`prepare_threshold=None`).
"""
import os
import sqlite3
from pathlib import Path

from src.config import DATA_DIR, get_settings

SQLITE_STATE_DB = DATA_DIR / "sessions.db"


def get_database_url() -> str:
    """Ưu tiên biến môi trường trực tiếp `DATABASE_URL`, sau đó tới Settings (.env)."""
    raw = (os.getenv("DATABASE_URL") or get_settings().database_url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://") :]
    return raw


def is_postgres_configured() -> bool:
    return get_database_url().startswith("postgresql://")


def get_storage_backend_name() -> str:
    return "postgresql" if is_postgres_configured() else "sqlite"


def open_postgres_conn():
    """Mở kết nối psycopg v3 an toàn với Neon Pooled / Supabase Pooler (`prepare_threshold=None`)."""
    import psycopg

    url = get_database_url()
    return psycopg.connect(
        url,
        autocommit=True,
        prepare_threshold=None,
        connect_timeout=10,
    )


def open_sqlite_conn(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or SQLITE_STATE_DB
    target.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(str(target))
