# src/olap/fewshot_retriever.py
"""
BM25 Few-shot SQL Retriever (0-token, Anti-Leakage).
Trích xuất Top-K ví dụ Text-to-SQL gần nhất từ `data/eval/train_olist_sql.jsonl`
bằng BM25 song ngữ Việt-Anh để bổ sung ngữ cảnh mẫu vào SQL Agent Prompt.
Tự động chặn rò rỉ dữ liệu (data leakage): loại trừ mọi ví dụ trùng hoặc quá giống
với câu hỏi đang đánh giá (Jaccard >= 0.72 hoặc nằm trong `exclude_queries`).
"""
import json
import math
import re
from functools import lru_cache
from pathlib import Path

from src.config import DATA_DIR
from src.olap.schema_linker import _tokenize

TRAIN_JSONL_PATH = DATA_DIR / "eval" / "train_olist_sql.jsonl"
_USER_Q_MARKER = "CÂU HỎI NGƯỜI DÙNG:"


def _norm_q(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@lru_cache(maxsize=2)
def load_fewshot_corpus(path_str: str = str(TRAIN_JSONL_PATH)) -> list[dict]:
    """Đọc và chuẩn hóa tập ví dụ SQL mẫu từ train_olist_sql.jsonl (cache trong RAM)."""
    path = Path(path_str)
    if not path.exists():
        return []

    items: list[dict] = []
    seen_q: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            msgs = row.get("messages") or []
            if len(msgs) < 3:
                continue
            user_content = str(msgs[1].get("content") or "")
            if _USER_Q_MARKER in user_content:
                question = user_content.split(_USER_Q_MARKER, 1)[1].strip()
            else:
                question = user_content.strip()

            asst_content = str(msgs[2].get("content") or "").strip()
            start, end = asst_content.find("{"), asst_content.rfind("}")
            if start == -1 or end <= start:
                continue
            plan = json.loads(asst_content[start : end + 1])
            sql = (plan.get("sql") or "").strip()
            if not question or not sql:
                continue

            nq = _norm_q(question)
            if nq in seen_q:
                continue
            seen_q.add(nq)
            toks = _tokenize(question)
            items.append(
                {
                    "question": question,
                    "norm_question": nq,
                    "sql": sql,
                    "tokens": toks,
                    "token_set": set(toks),
                }
            )
        except Exception:
            continue
    return items


def retrieve_fewshot_examples(
    user_query: str,
    top_k: int = 3,
    exclude_queries: set[str] | None = None,
    corpus_path: Path | None = None,
) -> str:
    """
    Trả về chuỗi prompt chứa Top-K ví dụ SQL mẫu gần nhất bằng BM25.
    Chống data leakage: không bao giờ trả về ví dụ trùng hoặc gần trùng (Jaccard >= 0.72)
    với câu hỏi đang hỏi hoặc tập câu hỏi kiểm thử trong `exclude_queries`.
    """
    corpus = load_fewshot_corpus(str(corpus_path or TRAIN_JSONL_PATH))
    if not corpus or top_k <= 0:
        return ""

    norm_user = _norm_q(user_query)
    q_tokens = _tokenize(user_query)
    q_set = set(q_tokens)
    if not q_tokens:
        return ""

    excluded_norms = {_norm_q(q) for q in (exclude_queries or set()) if q}
    excluded_sets = [set(_tokenize(q)) for q in (exclude_queries or set()) if q]

    candidates: list[dict] = []
    for item in corpus:
        if item["norm_question"] == norm_user or item["norm_question"] in excluded_norms:
            continue
        if _jaccard(q_set, item["token_set"]) >= 0.72:
            continue
        if any(_jaccard(es, item["token_set"]) >= 0.78 for es in excluded_sets):
            continue
        candidates.append(item)

    if not candidates:
        return ""

    n_docs = len(candidates)
    avgdl = sum(len(c["tokens"]) for c in candidates) / max(1, n_docs)
    df: dict[str, int] = {}
    for c in candidates:
        for w in c["token_set"]:
            df[w] = df.get(w, 0) + 1

    k1, b = 1.5, 0.75
    scored: list[tuple[float, dict]] = []
    for c in candidates:
        dl = len(c["tokens"]) or 1
        tf: dict[str, int] = {}
        for w in c["tokens"]:
            tf[w] = tf.get(w, 0) + 1
        score = 0.0
        for qw in q_tokens:
            if qw not in tf:
                continue
            idf = math.log(1 + (n_docs - df.get(qw, 0) + 0.5) / (df.get(qw, 0) + 0.5))
            score += idf * (tf[qw] * (k1 + 1)) / (tf[qw] + k1 * (1 - b + b * (dl / avgdl)))
        if score > 0:
            scored.append((score, c))

    scored.sort(key=lambda x: x[0], reverse=True)
    picked = [item for _, item in scored[:top_k]]
    if not picked:
        return ""

    lines = ["VÍ DỤ SQL DUCKDB MẪU TƯƠNG TỰ (FEW-SHOT RAG — THAM KHẢO CÚ PHÁP):"]
    for idx, ex in enumerate(picked, 1):
        lines.append(f"- Ví dụ {idx}: \"{ex['question']}\"\n  SQL: {ex['sql']}")
    return "\n".join(lines)
