# src/olap/duckdb_engine.py
import threading
import time

import duckdb
import pandas as pd

from src.config import PARQUET_DETAIL_DIR, PARQUET_GOLD_DIR, get_settings


class DuckDBEngine:
    def __init__(self):
        self.settings = get_settings()
        self._lock = threading.RLock()
        self.conn = duckdb.connect(":memory:")
        self.conn.execute(f"SET memory_limit='{self.settings.duckdb_memory_limit}'")
        self._register_parquet_views()

    def cursor(self) -> duckdb.DuckDBPyConnection:
        """Tạo cursor độc lập theo từng thread nhưng dùng chung toàn bộ Parquet Views trong bộ nhớ."""
        return self.conn.cursor()

    def register_parquet_view(
        self,
        view_name: str,
        parquet_posix_path: str,
        exclude_columns: list[str] | None = None,
    ) -> None:
        """
        Đăng ký View Parquet an toàn đa luồng (Thread-Safe).
        Nếu có `exclude_columns` (Auto-PII), loại trừ trực tiếp ở tầng DuckDB View
        bằng `SELECT * EXCLUDE (...)` để chống rò rỉ kể cả khi chạy `SELECT *`.
        """
        with self._lock:
            cur = self.conn.cursor()
            try:
                if exclude_columns:
                    safe_excl = ", ".join(f'"{c.replace(chr(34), "")}"' for c in exclude_columns if c)
                    sql = (
                        f"CREATE OR REPLACE VIEW {view_name} AS "
                        f"SELECT * EXCLUDE ({safe_excl}) FROM read_parquet('{parquet_posix_path}')"
                    )
                else:
                    sql = f"CREATE OR REPLACE VIEW {view_name} AS SELECT * FROM read_parquet('{parquet_posix_path}')"
                cur.execute(sql)
            finally:
                cur.close()

    def drop_view(self, view_name: str) -> None:
        """Xóa DuckDB View an toàn đa luồng khi người dùng gỡ nguồn dữ liệu."""
        with self._lock:
            cur = self.conn.cursor()
            try:
                cur.execute(f"DROP VIEW IF EXISTS {view_name}")
            finally:
                cur.close()

    def _register_parquet_views(self):
        """Tự động đăng ký toàn bộ file Parquet trong gold/ và detail/ thành View để truy vấn."""
        for folder in (PARQUET_GOLD_DIR, PARQUET_DETAIL_DIR):
            if not folder.exists():
                continue
            for p_file in folder.glob("*.parquet"):
                self.register_parquet_view(p_file.stem, p_file.as_posix())

    def execute_safe(self, safe_sql: str, timeout_sec: float | None = None) -> tuple[pd.DataFrame, float]:
        """
        Thực thi câu SQL đã qua kiểm duyệt AST + EXPLAIN trên cursor riêng (Thread-Safe)
        kèm cơ chế ngắt truy vấn C++ native (cur.interrupt) nếu vượt query_timeout_sec.
        """
        limit_sec = float(timeout_sec if timeout_sec is not None else self.settings.query_timeout_sec)
        cur = self.conn.cursor()
        timed_out = threading.Event()

        def _cancel_on_timeout():
            timed_out.set()
            try:
                cur.interrupt()
            except Exception:
                pass

        timer = threading.Timer(limit_sec, _cancel_on_timeout)
        timer.daemon = True
        t0 = time.perf_counter()
        timer.start()
        try:
            df = cur.execute(safe_sql).fetchdf()
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            return df, latency_ms
        except Exception as exc:
            if timed_out.is_set():
                raise TimeoutError(
                    f"Truy vấn vượt quá giới hạn thời gian cho phép ({limit_sec:.1f}s) và đã bị ngắt an toàn."
                ) from exc
            raise
        finally:
            timer.cancel()
            cur.close()
