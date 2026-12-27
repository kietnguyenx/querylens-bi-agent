# src/context/kb_store.py
"""
Business Context Knowledge Base (Lightweight BM25 RAG).
Cho phép doanh nghiệp lưu mục tiêu KPI quý, ngân sách Marketing, biên lợi nhuận hoặc tải trực tiếp
tài liệu nội bộ (.pdf / .docx / .txt / .md) để Strategy Agent đối chiếu số liệu SQL với mục tiêu công ty.
"""
import io
import json
import math
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from src.config import DATA_DIR

KB_PATH = DATA_DIR / "context_kb.json"
ALLOWED_CONTEXT_EXTS = {".pdf", ".docx", ".txt", ".md"}
MAX_CONTEXT_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_\u00C0-\u1EF9]+")


def _load_docs() -> list[dict[str, Any]]:
    if not KB_PATH.exists():
        return []
    try:
        data = json.loads(KB_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_docs(docs: list[dict[str, Any]]) -> None:
    KB_PATH.parent.mkdir(parents=True, exist_ok=True)
    KB_PATH.write_text(json.dumps(docs, ensure_ascii=False, indent=2), encoding="utf-8")


def list_context_docs() -> list[dict[str, Any]]:
    return _load_docs()


def add_context_doc(title: str, content: str) -> dict[str, Any]:
    clean_title = (title or "").strip()[:80]
    clean_content = (content or "").strip()
    if not clean_title or not clean_content:
        raise ValueError("Tiêu đề và nội dung bối cảnh doanh nghiệp không được để trống.")
    if len(clean_content) > 25_000:
        clean_content = clean_content[:25_000]

    doc = {
        "id": f"ctx_{int(time.time() * 1000) % 10_000_000}",
        "title": clean_title,
        "content": clean_content,
        "char_count": len(clean_content),
    }
    docs = _load_docs()
    docs.insert(0, doc)
    _save_docs(docs[:20])  # Giới hạn tối đa 20 tài liệu bối cảnh gọn nhẹ
    return doc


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
    """Đọc nội dung .pdf/.docx/.txt/.md và lưu vào Business Context KB."""
    extracted = extract_text_from_context_file(filename, content)
    if not extracted:
        raise ValueError(f"Không trích xuất được văn bản từ file '{filename}' (file có thể là ảnh scan).")
    doc_title = (title or Path(filename).stem).strip()
    return add_context_doc(title=doc_title, content=extracted)


def delete_context_doc(doc_id: str) -> bool:
    docs = _load_docs()
    remaining = [d for d in docs if d.get("id") != doc_id]
    if len(remaining) == len(docs):
        return False
    _save_docs(remaining)
    return True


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
    docs = _load_docs()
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
    # Kể cả khi câu hỏi không trùng từ khóa chính xác, vẫn lấy top_k tài liệu bối cảnh cốt lõi đầu tiên
    return [{"title": t, "snippet": c} for _, t, c in scored[: max(1, top_k)]]
