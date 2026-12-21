# scripts/stress_test_10m.py
r"""
DuckDB + Parquet ZSTD Stress Test (1M -> 10M rows)
Chứng minh hiệu quả kiến trúc 2 tầng (Detail Parquet vs Pre-Aggregated Gold Mart):
- Sinh dữ liệu thương mại điện tử tổng hợp bằng DuckDB vectorized generator (siêu nhanh).
- So sánh độ trễ truy vấn Full-Scan Detail vs Gold Mart trên cùng một câu hỏi nghiệp vụ.

Cách chạy:
  .\.venv\Scripts\python.exe scripts/stress_test_10m.py --rows 1000000
  .\.venv\Scripts\python.exe scripts/stress_test_10m.py --rows 10000000
"""
import argparse
import shutil
import statistics
import time
from pathlib import Path

import duckdb

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STRESS_DIR = PROJECT_ROOT / "data" / "parquet" / "_stress_tmp"


def _bench_query(conn: duckdb.DuckDBPyConnection, sql: str, runs: int = 5) -> float:
    times_ms = []
    for _ in range(runs):
        t0 = time.perf_counter()
        conn.execute(sql).fetchall()
        times_ms.append((time.perf_counter() - t0) * 1000)
    return round(statistics.median(times_ms), 2)


def run_stress_test(num_rows: int, keep_files: bool = False):
    STRESS_DIR.mkdir(parents=True, exist_ok=True)
    detail_path = STRESS_DIR / f"stress_detail_{num_rows}.parquet"
    gold_path = STRESS_DIR / f"stress_gold_{num_rows}.parquet"

    conn = duckdb.connect(":memory:")
    conn.execute("SET memory_limit='2GB'")

    print(f"Generating {num_rows:,} synthetic orders -> Parquet ZSTD...")
    t0 = time.perf_counter()
    conn.execute(
        f"""
        COPY (
            SELECT
                i AS order_id,
                DATE '2024-01-01' + CAST((i % 365) AS INTEGER) AS order_date,
                CASE (i % 6)
                    WHEN 0 THEN 'electronics'
                    WHEN 1 THEN 'home_appliances'
                    WHEN 2 THEN 'fashion'
                    WHEN 3 THEN 'health_beauty'
                    WHEN 4 THEN 'furniture'
                    ELSE 'sports'
                END AS category_name,
                CASE WHEN (i % 20) = 0 THEN 'canceled' ELSE 'delivered' END AS order_status,
                ROUND(25.0 + (i % 450) * 0.73, 2) AS price,
                CASE WHEN (i % 13) = 0 THEN 1 ELSE 0 END AS is_late
            FROM range({num_rows}) t(i)
        ) TO '{detail_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    gen_sec = round(time.perf_counter() - t0, 2)
    detail_mb = round(detail_path.stat().st_size / (1024 * 1024), 2)

    print("Building pre-aggregated Gold Mart Parquet...")
    conn.execute(
        f"""
        COPY (
            SELECT
                DATE_TRUNC('month', order_date)::DATE AS order_month,
                category_name,
                COUNT(*) AS total_orders,
                SUM(CASE WHEN order_status = 'delivered' THEN 1 ELSE 0 END) AS delivered_orders,
                SUM(is_late) AS late_orders,
                ROUND(SUM(CASE WHEN order_status = 'delivered' THEN price ELSE 0 END), 2) AS net_revenue
            FROM read_parquet('{detail_path.as_posix()}')
            GROUP BY 1, 2
        ) TO '{gold_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    gold_kb = round(gold_path.stat().st_size / 1024, 2)

    detail_sql = f"""
        SELECT
            category_name,
            ROUND(SUM(CASE WHEN order_status = 'delivered' THEN price ELSE 0 END), 2) AS net_revenue,
            ROUND(SUM(is_late) * 100.0 / COUNT(*), 2) AS late_pct
        FROM read_parquet('{detail_path.as_posix()}')
        GROUP BY 1
        ORDER BY 2 DESC
    """
    gold_sql = f"""
        SELECT
            category_name,
            ROUND(SUM(net_revenue), 2) AS net_revenue,
            ROUND(SUM(late_orders) * 100.0 / SUM(total_orders), 2) AS late_pct
        FROM read_parquet('{gold_path.as_posix()}')
        GROUP BY 1
        ORDER BY 2 DESC
    """

    detail_ms = _bench_query(conn, detail_sql, runs=5)
    gold_ms = _bench_query(conn, gold_sql, runs=5)
    speedup = round(detail_ms / gold_ms, 1) if gold_ms > 0 else 0.0

    print("\n=== DUCKDB + PARQUET STRESS TEST RESULTS ===")
    print(f"Rows generated : {num_rows:,} rows in {gen_sec}s")
    print(f"Detail Parquet : {detail_mb} MB (ZSTD) -> Median Query: {detail_ms} ms")
    print(f"Gold Mart      : {gold_kb} KB (ZSTD)   -> Median Query: {gold_ms} ms")
    print(f"Speedup Factor : {speedup}x faster on Gold Mart")

    conn.close()
    if not keep_files and STRESS_DIR.exists():
        shutil.rmtree(STRESS_DIR, ignore_errors=True)
        print("Cleaned up temporary stress test parquet files.")


def main():
    parser = argparse.ArgumentParser(description="QueryLens DuckDB/Parquet 1M-10M Stress Test")
    parser.add_argument("--rows", type=int, default=1_000_000, help="Số dòng giả lập (VD: 1000000 hoặc 10000000)")
    parser.add_argument("--keep", action="store_true", help="Giữ lại file parquet tạm sau khi test")
    args = parser.parse_args()
    run_stress_test(args.rows, args.keep)


if __name__ == "__main__":
    main()
