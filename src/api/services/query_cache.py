# src/api/services/query_cache.py
"""
Normalized TTL Query Cache (0-Token & < 5ms cho các câu hỏi lặp lại).
Thread-safe, tự động loại bỏ bản ghi hết hạn (TTL), giới hạn dung lượng (max_entries),
và theo dõi số liệu vận hành thực tế (`hits`, `misses`, `hit_rate_pct`, `estimated_saved_ms`).
"""
import copy
import re
import threading
import time
from collections import OrderedDict
from typing import Any

_DEFAULT_SAVED_LLM_MS = 2300.0


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


class QueryCache:
    def __init__(self, ttl_sec: float = 300.0, max_entries: int = 128):
        self.ttl_sec = ttl_sec
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._store: OrderedDict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._estimated_saved_ms = 0.0

    @staticmethod
    def make_key(
        dataset: str,
        query: str,
        selected_metric: str | None = None,
        model: str | None = None,
    ) -> tuple[str, str, str, str]:
        return (
            (dataset or "olist").strip().lower(),
            _normalize_text(query),
            (selected_metric or "").strip().lower(),
            (model or "default").strip().lower(),
        )

    def get(
        self,
        dataset: str,
        query: str,
        selected_metric: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any] | None:
        key = self.make_key(dataset, query, selected_metric, model)
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None
            expires_at, payload = entry
            if now > expires_at:
                del self._store[key]
                self._misses += 1
                return None
            self._store.move_to_end(key)
            self._hits += 1
            telem = payload.get("telemetry") or {}
            saved = float(telem.get("latency_ms") or _DEFAULT_SAVED_LLM_MS)
            self._estimated_saved_ms += saved
            return copy.deepcopy(payload)

    def set(
        self,
        dataset: str,
        query: str,
        payload: dict[str, Any],
        selected_metric: str | None = None,
        model: str | None = None,
    ) -> None:
        key = self.make_key(dataset, query, selected_metric, model)
        expires_at = time.monotonic() + self.ttl_sec
        with self._lock:
            self._store[key] = (expires_at, copy.deepcopy(payload))
            self._store.move_to_end(key)
            while len(self._store) > self.max_entries:
                self._store.popitem(last=False)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._hits + self._misses
            hit_rate = round((self._hits * 100.0) / total, 2) if total > 0 else 0.0
            return {
                "hits": self._hits,
                "misses": self._misses,
                "total_requests": total,
                "hit_rate_pct": hit_rate,
                "cached_entries": len(self._store),
                "max_entries": self.max_entries,
                "ttl_sec": self.ttl_sec,
                "estimated_saved_ms": round(self._estimated_saved_ms, 1),
            }

    def reset_stats(self) -> None:
        with self._lock:
            self._hits = 0
            self._misses = 0
            self._estimated_saved_ms = 0.0

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


query_cache = QueryCache(ttl_sec=300.0, max_entries=128)
