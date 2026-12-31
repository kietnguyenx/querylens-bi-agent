# src/context/kb_store.py
"""
Business Context Knowledge Base (PostgreSQL Neon/Supabase -> SQLite Fallback + BM25 RAG).
Lưu trữ mục tiêu KPI quý, ngân sách Marketing, biên lợi nhuận hoặc tài liệu tải lên (.pdf / .docx / .txt / .md)
trực tiếp trong bảng SQL `business_context_docs` (không còn lưu file JSON rời rạc).
"""
import io
import math
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from src.config import DATA_DIR
from src.db.connection import (
    SQLITE_STATE_DB,
    is_postgres_configured,
    open_postgres_conn,
    open_sqlite_conn,
)

# Giữ tên cũ để tương thích ngược nếu test dọn file cũ
KB_PATH = DATA_DIR / "context_kb.json"
MAX_CONTEXT_DOCS = 20
ALLOWED_CONTEXT_EXTS = {".pdf", ".docx", ".txt", ".md"}
MAX_CONTEXT_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_\u00C0-\u1EF9]+")
_PG_KB_INITIALIZED = False

_DDL_KB_TABLE = """
CREATE TABLE IF NOT EXISTS business_context_docs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    char_count INTEGER NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
)
"""


def _ensure_pg_kb_schema(conn) -> None:
    global _PG_KB_INITIALIZED
    if _PG_KB_INITIALIZED:
        return
    with conn.cursor() as cur:
        cur.execute(_DDL_KB_TABLE)
    _PG_KB_INITIALIZED = True


def _get_sqlite_conn():
    conn = open_sqlite_conn(SQLITE_STATE_DB)
    conn.execute(_DDL_KB_TABLE)
    return conn


def list_context_docs() -> list[dict[str, Any]]:
    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_kb_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, title, content, char_count
                    FROM business_context_docs
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (MAX_CONTEXT_DOCS,),
                )
                rows = cur.fetchall()
    else:
        with _get_sqlite_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, title, content, char_count
                FROM business_context_docs
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (MAX_CONTEXT_DOCS,),
            ).fetchall()

    return [
        {"id": r[0], "title": r[1], "content": r[2], "char_count": int(r[3])}
        for r in rows
    ]


def add_context_doc(title: str, content: str) -> dict[str, Any]:
    clean_title = (title or "").strip()[:80]
    clean_content = (content or "").strip()
    if not clean_title or not clean_content:
        raise ValueError("Tiêu đề và nội dung bối cảnh doanh nghiệp không được để trống.")
    if len(clean_content) > 25_000:
        clean_content = clean_content[:25_000]

    now = time.time()
    doc_id = f"ctx_{int(now * 1000) % 100_000_000}"
    char_count = len(clean_content)

    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_kb_schema(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO business_context_docs (id, title, content, char_count, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                        title = EXCLUDED.title,
                        content = EXCLUDED.content,
                        char_count = EXCLUDED.char_count,
                        created_at = EXCLUDED.created_at
                    """,
                    (doc_id, clean_title, clean_content, char_count, now),
                )
                cur.execute(
                    """
                    DELETE FROM business_context_docs
                    WHERE id NOT IN (
                        SELECT id FROM business_context_docs
                        ORDER BY created_at DESC
                        LIMIT %s
                    )
                    """,
                    (MAX_CONTEXT_DOCS,),
                )
    else:
        with _get_sqlite_conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO business_context_docs (id, title, content, char_count, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_id, clean_title, clean_content, char_count, now),
            )
            conn.execute(
                """
                DELETE FROM business_context_docs
                WHERE id NOT IN (
                    SELECT id FROM business_context_docs
                    ORDER BY created_at DESC
                    LIMIT ?
                )
                """,
                (MAX_CONTEXT_DOCS,),
            )

    return {
        "id": doc_id,
        "title": clean_title,
        "content": clean_content,
        "char_count": char_count,
    }


def extract_text_from_context_file(filename: str, content: bytes) -> str:
    """Trích xuất văn bản sạch từ file tài liệu doanh nghiệp (.pdf, .docx, .txt, .md)."""
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_CONTEXT_EXTS:
        raise ValueError("Chỉ hỗ trợ tài liệu bối cảnh định dạng .pdf, .docx, .txt hoặc .md.")
    if not content:
        raise ValueError("File tài liệu đang rỗng.")
    if len(content) > MAX_CONTEXT_UPLOAD_BYTES:
        raise ValueError("Kích thước file tài liệu vượt quá giới hạn 10 MB.")

    if ext in {".txt", ".md"}:
        return content.decode("utf-8", errors="replace").strip()

    if ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            paragraphs: list[str] = []
            for para in root.iter(f"{ns}p"):
                texts = [t.text for t in para.iter(f"{ns}t") if t.text]
                line = "".join(texts).strip()
                if line:
                    paragraphs.append(line)
            return "\n".join(paragraphs).strip()
        except Exception as exc:
            raise ValueError(f"Không thể đọc file DOCX '{filename}': {exc}") from exc

    # .pdf via pypdf
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        pages_text = [(page.extract_text() or "").strip() for page in reader.pages[:50]]
        return "\n\n".join(p for p in pages_text if p).strip()
    except Exception as exc:
        raise ValueError(f"Không thể đọc file PDF '{filename}': {exc}") from exc


def ingest_context_file(filename: str, content: bytes, title: str | None = None) -> dict[str, Any]:
    """Đọc nội dung .pdf/.docx/.txt/.md và lưu vào bảng business_context_docs."""
    extracted = extract_text_from_context_file(filename, content)
    if not extracted:
        raise ValueError(f"Không trích xuất được văn bản từ file '{filename}' (file có thể là ảnh scan).")
    doc_title = (title or Path(filename).stem).strip()
    return add_context_doc(title=doc_title, content=extracted)


def delete_context_doc(doc_id: str) -> bool:
    if is_postgres_configured():
        with open_postgres_conn() as conn:
            _ensure_pg_kb_schema(conn)
            with conn.cursor() as cur:
                cur.execute("DELETE FROM business_context_docs WHERE id = %s", (doc_id,))
                return cur.rowcount > 0

    with _get_sqlite_conn() as conn:
        cur = conn.execute("DELETE FROM business_context_docs WHERE id = ?", (doc_id,))
        return cur.rowcount > 0


def _chunk_text(text: str, max_chars: int = 420) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[str] = []
    for p in paragraphs:
        if len(p) <= max_chars:
            chunks.append(p)
        else:
            for i in range(0, len(p), max_chars):
                chunks.append(p[i : i + max_chars].strip())
    return chunks or [text[:max_chars]]


def retrieve_business_context(query: str, top_k: int = 3) -> list[dict[str, str]]:
    """Truy xuất Top-K đoạn tài liệu KPI / Ngân sách doanh nghiệp liên quan nhất bằng BM25."""
    docs = list_context_docs()
    if not docs:
        return []

    records: list[tuple[str, str, list[str]]] = []
    for d in docs:
        title = d.get("title", "Tài liệu công ty")
        for chunk in _chunk_text(d.get("content", "")):
            toks = [t.lower() for t in _TOKEN_RE.findall(f"{title} {chunk}")]
            if toks:
                records.append((title, chunk, toks))

    if not records:
        return []

    q_toks = [t.lower() for t in _TOKEN_RE.findall(query or "")]
    n_docs = len(records)
    avgdl = sum(len(r[2]) for r in records) / max(1, n_docs)

    df: dict[str, int] = {}
    for _, _, toks in records:
        for w in set(toks):
            df[w] = df.get(w, 0) + 1

    k1, b = 1.5, 0.75
    scored: list[tuple[float, str, str]] = []
    for title, chunk, toks in records:
        dl = len(toks) or 1
        tf: dict[str, int] = {}
        for w in toks:
            tf[w] = tf.get(w, 0) + 1
        score = 0.0
        for qw in q_toks:
            if qw not in tf:
                continue
            idf = math.log(1 + (n_docs - df.get(qw, 0) + 0.5) / (df.get(qw, 0) + 0.5))
            score += idf * (tf[qw] * (k1 + 1)) / (tf[qw] + k1 * (1 - b + b * (dl / avgdl)))
        scored.append((score, title, chunk))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [{"title": t, "snippet": c} for _, t, c in scored[: max(1, top_k)]]
