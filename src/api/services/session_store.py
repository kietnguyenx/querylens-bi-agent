# src/api/services/session_store.py
"""
Zero-Login Cross-Device Workspace Sync Store (PostgreSQL Neon/Supabase -> SQLite Fallback).
Lưu trữ bền vững lịch sử phân tích theo mã Workspace (?ws=ql-xxxxxx) giữa Laptop & Điện thoại.
"""
import json
import re
from datetime import datetime
from typing import Any

from src.db.connection import (
    SQLITE_STATE_DB,
    is_postgres_configured,
    open_postgres_conn,
    open_sqlite_conn,
)

DB_PATH = SQLITE_STATE_DB
MAX_SESSIONS_PER_WORKSPACE = 30
_WS_RE = re.compile(r"^[a-zA-Z0-9_-]{4,32}$")
_PG_INITIALIZED = False

_DDL_TABLE = """
CREATE TABLE IF NOT EXISTS workspace_sessions (
    id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    dataset TEXT NOT NULL,
    query TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (workspace_id, id)
)
"""
_DDL_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_ws_created ON workspace_sessions (workspace_id, created_at DESC)"
)


def _validate_ws_id(workspace_id: str) -> str:
    ws = (workspace_id or "").strip()
    if not _WS_RE.match(ws):
        raise ValueError("Mã workspace không hợp lệ (chỉ gồm chữ, số, '-', '_', dài 4-32 ký tự).")
    return ws


def _ensure_pg_schema(conn) -> None:
    global _PG_INITIALIZED
    if _PG_INITIALIZED:
        return
    with conn.cursor() as cur:
        cur.execute(_DDL_TABLE)
        cur.execute(_DDL_INDEX)
    _PG_INITIALIZED = True


def _get_sqlite_conn():
    conn = open_sqlite_conn(DB_PATH)
    conn.execute(_DDL_TABLE)
    conn.execute(_DDL_INDEX)
    return conn


def list_workspace_sessions(workspace_id: str) -> list[dict[str, Any]]:
    ws = _validate_ws_id(workspace_id)
    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, dataset, query, timestamp, response_json
                    FROM workspace_sessions
                    WHERE workspace_id = %s
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (ws, MAX_SESSIONS_PER_WORKSPACE),
                )
                rows = cur.fetchall()
    else:
        with _get_sqlite_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, dataset, query, timestamp, response_json
                FROM workspace_sessions
                WHERE workspace_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (ws, MAX_SESSIONS_PER_WORKSPACE),
            ).fetchall()

    return [
        {
            "id": r[0],
            "dataset": r[1],
            "query": r[2],
            "timestamp": r[3],
            "response": json.loads(r[4]),
        }
        for r in rows
    ]


def save_workspace_session(
    workspace_id: str,
    session_id: str,
    dataset: str,
    query: str,
    timestamp: str,
    response: dict[str, Any],
) -> None:
    ws = _validate_ws_id(workspace_id)
    now = datetime.now().timestamp()
    payload_str = json.dumps(response, ensure_ascii=False)

    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM workspace_sessions WHERE workspace_id = %s AND query = %s",
                    (ws, query),
                )
                cur.execute(
                    """
                    INSERT INTO workspace_sessions
                        (id, workspace_id, dataset, query, timestamp, response_json, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (workspace_id, id) DO UPDATE SET
                        dataset = EXCLUDED.dataset,
                        query = EXCLUDED.query,
                        timestamp = EXCLUDED.timestamp,
                        response_json = EXCLUDED.response_json,
                        created_at = EXCLUDED.created_at
                    """,
                    (session_id, ws, dataset, query, timestamp, payload_str, now),
                )
                cur.execute(
                    """
                    DELETE FROM workspace_sessions
                    WHERE workspace_id = %s AND id NOT IN (
                        SELECT id FROM workspace_sessions
                        WHERE workspace_id = %s
                        ORDER BY created_at DESC
                        LIMIT %s
                    )
                    """,
                    (ws, ws, MAX_SESSIONS_PER_WORKSPACE),
                )
        return

    with _get_sqlite_conn() as conn:
        conn.execute(
            "DELETE FROM workspace_sessions WHERE workspace_id = ? AND query = ?",
            (ws, query),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO workspace_sessions
                (id, workspace_id, dataset, query, timestamp, response_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (session_id, ws, dataset, query, timestamp, payload_str, now),
        )
        conn.execute(
            """
            DELETE FROM workspace_sessions
            WHERE workspace_id = ? AND id NOT IN (
                SELECT id FROM workspace_sessions
                WHERE workspace_id = ?
                ORDER BY created_at DESC
                LIMIT ?
            )
            """,
            (ws, ws, MAX_SESSIONS_PER_WORKSPACE),
        )


def delete_workspace_session(workspace_id: str, session_id: str) -> bool:
    ws = _validate_ws_id(workspace_id)
    sid = (session_id or "").strip()
    if not sid:
        return False

    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM workspace_sessions WHERE workspace_id = %s AND id = %s",
                    (ws, sid),
                )
                return cur.rowcount > 0

    with _get_sqlite_conn() as conn:
        cur = conn.execute(
            "DELETE FROM workspace_sessions WHERE workspace_id = ? AND id = ?",
            (ws, sid),
        )
        return cur.rowcount > 0


def clear_workspace_sessions(workspace_id: str) -> None:
    ws = _validate_ws_id(workspace_id)
    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_schema(conn)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM workspace_sessions WHERE workspace_id = %s", (ws,))
        return

    with _get_sqlite_conn() as conn:
        conn.execute("DELETE FROM workspace_sessions WHERE workspace_id = ?", (ws,))
