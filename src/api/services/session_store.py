# src/api/services/session_store.py
"""
Zero-Login Cross-Device Workspace Sync Store (SQLite).
Cho phép người dùng đồng bộ lịch sử phân tích giữa Laptop & Điện thoại
qua mã Workspace (?ws=ql-xxxxxx) mà không cần đăng nhập tài khoản.
"""
import json
import re
import sqlite3
from datetime import datetime
from typing import Any

from src.config import DATA_DIR

DB_PATH = DATA_DIR / "sessions.db"
MAX_SESSIONS_PER_WORKSPACE = 30
_WS_RE = re.compile(r"^[a-zA-Z0-9_-]{4,32}$")


def _validate_ws_id(workspace_id: str) -> str:
    ws = (workspace_id or "").strip()
    if not _WS_RE.match(ws):
        raise ValueError("Mã workspace không hợp lệ (chỉ gồm chữ, số, '-', '_', dài 4-32 ký tự).")
    return ws


def _get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_sessions (
            id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            dataset TEXT NOT NULL,
            query TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY (workspace_id, id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ws_created ON workspace_sessions (workspace_id, created_at DESC)"
    )
    return conn


def list_workspace_sessions(workspace_id: str) -> list[dict[str, Any]]:
    ws = _validate_ws_id(workspace_id)
    with _get_conn() as conn:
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
    with _get_conn() as conn:
        # Xóa bản trùng câu hỏi trong cùng workspace để đưa lên đầu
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
            (session_id, ws, dataset, query, timestamp, json.dumps(response, ensure_ascii=False), now),
        )
        # Giữ tối đa MAX_SESSIONS_PER_WORKSPACE bản ghi mới nhất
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
    with _get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM workspace_sessions WHERE workspace_id = ? AND id = ?",
            (ws, sid),
        )
        return cur.rowcount > 0


def clear_workspace_sessions(workspace_id: str) -> None:
    ws = _validate_ws_id(workspace_id)
    with _get_conn() as conn:
        conn.execute("DELETE FROM workspace_sessions WHERE workspace_id = ?", (ws,))
