# scripts/ingest_olist_duckdb.py
from pathlib import Path
import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "data" / "raw"
DETAIL_DIR = BASE_DIR / "data" / "parquet" / "detail"
GOLD_DIR = BASE_DIR / "data" / "parquet" / "gold"

def _find_csv(filename: str) -> Path | None:
    matches = list(RAW_DIR.rglob(filename))
    return matches[0] if matches else None
    
def ingest_olist():
    DETAIL_DIR.mkdir(parents=True, exist_ok=True)
    GOLD_DIR.mkdir(parents=True, exist_ok=True)

    required = {
        "orders": "olist_orders_dataset.csv",
        "items": "olist_order_items_dataset.csv",
        "products": "olist_products_dataset.csv",
        "customers": "olist_customers_dataset.csv",
        "payments": "olist_order_payments_dataset.csv",
        "reviews": "olist_order_reviews_dataset.csv",
        "cat_trans": "product_category_name_translation.csv",
    }

    resolved = {k: _find_csv(v) for k, v in required.items()}
    missing = [required[k] for k, p in resolved.items() if p is None]
    if missing:
        print("❌ Thiếu file CSV Olist trong data/raw/:")
        for m in missing:
            print(f"   - {m}")
        print("👉 Tải bộ 'Brazilian E-Commerce Public Dataset by Olist' trên Kaggle rồi giải nén vào data/raw/")
        return

    con = duckdb.connect(":memory:")
    print("🦆 Đang nạp và làm sạch dữ liệu Olist vào tầng Detail Parquet...")

    # 1. Xuất tầng Detail Parquet (nén ZSTD)
    detail_queries = {
        "detail_orders": f"""
            SELECT
                order_id, customer_id, order_status,
                CAST(order_purchase_timestamp AS TIMESTAMP) AS order_purchase_timestamp,
                CAST(order_delivered_customer_date AS TIMESTAMP) AS order_delivered_customer_date,
                CAST(order_estimated_delivery_date AS TIMESTAMP) AS order_estimated_delivery_date
            FROM read_csv_auto('{resolved["orders"]}')
            WHERE order_id IS NOT NULL
        """,
        "detail_order_items": f"""
            SELECT
                oi.order_id, oi.order_item_id, oi.product_id, oi.seller_id,
                CAST(oi.price AS DOUBLE) AS price,
                CAST(oi.freight_value AS DOUBLE) AS freight_value,
                CAST(o.order_purchase_timestamp AS TIMESTAMP) AS order_purchase_timestamp
            FROM read_csv_auto('{resolved["items"]}') oi
            JOIN read_csv_auto('{resolved["orders"]}') o ON oi.order_id = o.order_id
        """,
        "detail_products": f"""
            SELECT
                p.product_id,
                COALESCE(t.product_category_name_english, p.product_category_name, 'other') AS category_name,
                CAST(p.product_weight_g AS DOUBLE) AS product_weight_g
            FROM read_csv_auto('{resolved["products"]}') p
            LEFT JOIN read_csv_auto('{resolved["cat_trans"]}') t
              ON p.product_category_name = t.product_category_name
        """,
        "detail_customers": f"""
            SELECT customer_id, customer_city, customer_state
            FROM read_csv_auto('{resolved["customers"]}')
        """,
        "detail_payments": f"""
            SELECT order_id, payment_type, CAST(payment_installments AS INT) AS payment_installments,
                   CAST(payment_value AS DOUBLE) AS payment_value
            FROM read_csv_auto('{resolved["payments"]}')
        """,
        "detail_reviews": f"""
            SELECT review_id, order_id, CAST(review_score AS INT) AS review_score
            FROM read_csv_auto('{resolved["reviews"]}')
        """,
    }

    for name, sql in detail_queries.items():
        out_path = DETAIL_DIR / f"{name}.parquet"
        con.execute(f"COPY ({sql}) TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_path}')").fetchone()[0]
        print(f"   ✅ {name}.parquet: {cnt:,} dòng")

    # 2. Sinh tầng Gold Marts (Tổng hợp sẵn cho tốc độ < 15ms)
    print("✨ Đang tạo tầng Gold Marts Parquet...")
    orders_p = DETAIL_DIR / "detail_orders.parquet"
    items_p = DETAIL_DIR / "detail_order_items.parquet"
    prods_p = DETAIL_DIR / "detail_products.parquet"

    gold_queries = {
        "gold_daily_sales": f"""
            SELECT
                CAST(o.order_purchase_timestamp AS DATE) AS order_date,
                COUNT(DISTINCT o.order_id) AS total_orders,
                COUNT(DISTINCT CASE WHEN o.order_status = 'delivered' THEN o.order_id END) AS delivered_orders,
                COUNT(DISTINCT CASE WHEN o.order_status IN ('canceled', 'unavailable') THEN o.order_id END) AS canceled_orders,
                COUNT(DISTINCT CASE WHEN o.order_status = 'delivered'
                    AND o.order_delivered_customer_date > o.order_estimated_delivery_date THEN o.order_id END) AS late_orders,
                ROUND(SUM(CASE WHEN o.order_status = 'delivered' THEN oi.price ELSE 0 END), 2) AS net_revenue,
                ROUND(SUM(oi.price + oi.freight_value), 2) AS gross_revenue
            FROM read_parquet('{orders_p}') o
            LEFT JOIN read_parquet('{items_p}') oi ON o.order_id = oi.order_id
            GROUP BY 1
            ORDER BY 1
        """,
        "gold_category_performance": f"""
            SELECT
                p.category_name,
                DATE_TRUNC('month', o.order_purchase_timestamp)::DATE AS order_month,
                COUNT(DISTINCT o.order_id) AS total_orders,
                ROUND(SUM(CASE WHEN o.order_status = 'delivered' THEN oi.price ELSE 0 END), 2) AS net_revenue,
                ROUND(SUM(oi.price + oi.freight_value), 2) AS gross_revenue
            FROM read_parquet('{items_p}') oi
            JOIN read_parquet('{orders_p}') o ON oi.order_id = o.order_id
            LEFT JOIN read_parquet('{prods_p}') p ON oi.product_id = p.product_id
            GROUP BY 1, 2
        """,
        "gold_seller_metrics": f"""
            SELECT
                oi.seller_id,
                COUNT(DISTINCT o.order_id) AS total_orders,
                ROUND(SUM(CASE WHEN o.order_status = 'delivered' THEN oi.price ELSE 0 END), 2) AS net_revenue,
                COUNT(DISTINCT CASE WHEN o.order_status = 'delivered'
                    AND o.order_delivered_customer_date > o.order_estimated_delivery_date THEN o.order_id END) AS late_orders
            FROM read_parquet('{items_p}') oi
            JOIN read_parquet('{orders_p}') o ON oi.order_id = o.order_id
            GROUP BY 1
        """,
    }

    for name, sql in gold_queries.items():
        out_path = GOLD_DIR / f"{name}.parquet"
        con.execute(f"COPY ({sql}) TO '{out_path}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_path}')").fetchone()[0]
        print(f"   ✅ {name}.parquet: {cnt:,} dòng")


if __name__ == "__main__":
    ingest_olist()