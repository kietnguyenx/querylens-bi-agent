# src/api/services/query_cache.py
"""
Normalized TTL Query Cache (0-Token & < 5ms cho các câu hỏi lặp lại).
Thread-safe, tự động loại bỏ bản ghi hết hạn (TTL) và giới hạn dung lượng (max_entries).
"""
import copy
import re
import threading
import time
from collections import OrderedDict
from typing import Any


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


class QueryCache:
    def __init__(self, ttl_sec: float = 300.0, max_entries: int = 128):
        self.ttl_sec = ttl_sec
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._store: OrderedDict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = OrderedDict()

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
                return None
            expires_at, payload = entry
            if now > expires_at:
                del self._store[key]
                return None
            self._store.move_to_end(key)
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

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


query_cache = QueryCache(ttl_sec=300.0, max_entries=128)
