# src/analytics/playbooks.py
"""
Deterministic Python Analytical Playbooks cho QueryLens v2.1.
Chạy hoàn toàn bằng Python (pandas/numpy) trên kết quả truy vấn SQL thực tế
để cung cấp số liệu định lượng chính xác 100% cho Strategy Agent (chống LLM bịa số):
1. Pareto 80/20 Concentration Analysis
2. Z-Score Time-Series Anomaly Detection
3. RFM Customer Segmentation (Recency - Frequency - Monetary)
4. Linear Trend Forecasting (Dự báo ngắn hạn 3 kỳ + R² & tốc độ tăng trưởng)
5. What-If Scenario Simulator (Mô phỏng tác động tăng trưởng / tối ưu SLA)
"""
import re
from typing import Any

import numpy as np
import pandas as pd

_TIME_COL_RE = re.compile(r"(?i)(^|_)(date|month|day|year|week|time|timestamp|quarter|ngay|thang|nam)(_|$)")
_CUST_COL_RE = re.compile(r"(?i)(customer|client|user|member|khach|buyer|account)_?id")
_AMT_COL_RE = re.compile(r"(?i)(revenue|amount|price|gmv|sales|value|spend|payment|total|doanh_thu|tien)")
_RATE_COL_RE = re.compile(r"(?i)(late|cancel|churn|defect|return|error|bounce).*(rate|pct|percent)|(rate|pct)$")


def compute_pareto_analysis(
    df: pd.DataFrame, dim_col: str, metric_col: str, top_k: int = 3
) -> dict[str, Any] | None:
    """Đo mức độ tập trung Pareto 80/20 của phân khúc/sản phẩm/kênh."""
    if df.empty or dim_col not in df.columns or metric_col not in df.columns:
        return None
    grouped = (
        df.groupby(dim_col, as_index=False)[metric_col]
        .sum()
        .dropna()
        .sort_values(metric_col, ascending=False)
    )
    grouped = grouped[grouped[metric_col] > 0]
    if len(grouped) < 3:
        return None

    total = float(grouped[metric_col].sum())
    if total <= 0:
        return None

    top_20_cnt = max(1, int(round(len(grouped) * 0.2)))
    top_20_share = round(float(grouped.head(top_20_cnt)[metric_col].sum()) * 100.0 / total, 1)
    top_items = [
        {
            "segment": str(r[dim_col]),
            "value": round(float(r[metric_col]), 2),
            "share_pct": round(float(r[metric_col]) * 100.0 / total, 1),
        }
        for _, r in grouped.head(top_k).iterrows()
    ]
    return {
        "dimension": dim_col,
        "metric": metric_col,
        "total_segments": len(grouped),
        "top_20_pct_count": top_20_cnt,
        "top_20_pct_share": top_20_share,
        "top_segments": top_items,
    }


def detect_zscore_anomalies(
    df: pd.DataFrame, time_col: str, metric_col: str, z_threshold: float = 1.6
) -> dict[str, Any] | None:
    """Phát hiện điểm tăng/giảm đột biến theo chuỗi thời gian bằng Z-Score."""
    if df.empty or time_col not in df.columns or metric_col not in df.columns:
        return None
    series = df[[time_col, metric_col]].dropna().copy()
    if len(series) < 4:
        return None

    vals = pd.to_numeric(series[metric_col], errors="coerce").dropna()
    if len(vals) < 4:
        return None

    mean_v = float(vals.mean())
    std_v = float(vals.std(ddof=0))
    if std_v <= 1e-9:
        return None

    series = series.loc[vals.index]
    series["z_score"] = (vals - mean_v) / std_v
    anomalies = series[series["z_score"].abs() >= z_threshold].sort_values(
        "z_score", key=lambda s: s.abs(), ascending=False
    )

    flagged = [
        {
            "period": str(r[time_col]),
            "value": round(float(r[metric_col]), 2),
            "z_score": round(float(r["z_score"]), 2),
            "direction": "spike" if float(r["z_score"]) > 0 else "drop",
            "pct_vs_mean": round(((float(r[metric_col]) - mean_v) / abs(mean_v)) * 100.0, 1) if mean_v else 0.0,
        }
        for _, r in anomalies.head(3).iterrows()
    ]
    return {
        "time_col": time_col,
        "metric": metric_col,
        "mean": round(mean_v, 2),
        "std": round(std_v, 2),
        "anomalies_found": len(flagged),
        "anomalies": flagged,
    }


def compute_rfm_segmentation(
    df: pd.DataFrame, customer_col: str, date_col: str, amount_col: str
) -> dict[str, Any] | None:
    """Phân nhóm khách hàng RFM (Champions, Loyal, Potential, At-Risk, Hibernating)."""
    if df.empty or any(c not in df.columns for c in (customer_col, date_col, amount_col)):
        return None
    work = df[[customer_col, date_col, amount_col]].dropna().copy()
    work[date_col] = pd.to_datetime(work[date_col], errors="coerce")
    work[amount_col] = pd.to_numeric(work[amount_col], errors="coerce")
    work = work.dropna()
    if work[customer_col].nunique() < 5:
        return None

    ref_date = work[date_col].max() + pd.Timedelta(days=1)
    rfm = work.groupby(customer_col, as_index=False).agg(
        recency=(date_col, lambda s: int((ref_date - s.max()).days)),
        frequency=(date_col, "count"),
        monetary=(amount_col, "sum"),
    )

    # Dùng rank percentile để an toàn kể cả khi nhiều khách có cùng frequency = 1
    r_score = pd.qcut(rfm["recency"].rank(method="first", ascending=False), q=4, labels=[1, 2, 3, 4]).astype(int)
    f_score = pd.qcut(rfm["frequency"].rank(method="first", ascending=True), q=4, labels=[1, 2, 3, 4]).astype(int)
    m_score = pd.qcut(rfm["monetary"].rank(method="first", ascending=True), q=4, labels=[1, 2, 3, 4]).astype(int)
    total_score = r_score + f_score + m_score

    def _label(score: int, r: int) -> str:
        if score >= 10:
            return "Champions"
        if score >= 8:
            return "Loyal"
        if r <= 2 and score >= 6:
            return "At-Risk"
        if score >= 6:
            return "Potential"
        return "Hibernating"

    rfm["segment"] = [_label(int(s), int(r)) for s, r in zip(total_score, r_score, strict=False)]
    total_rev = float(rfm["monetary"].sum()) or 1.0
    summary = rfm.groupby("segment", as_index=False).agg(
        customers=(customer_col, "count"),
        revenue=("monetary", "sum"),
        avg_recency_days=("recency", "mean"),
    )
    summary["revenue_share_pct"] = (summary["revenue"] * 100.0 / total_rev).round(1)
    summary = summary.sort_values("revenue", ascending=False)

    return {
        "total_customers": int(len(rfm)),
        "segments": [
            {
                "segment": str(r["segment"]),
                "customers": int(r["customers"]),
                "revenue": round(float(r["revenue"]), 2),
                "revenue_share_pct": float(r["revenue_share_pct"]),
                "avg_recency_days": round(float(r["avg_recency_days"]), 1),
            }
            for _, r in summary.iterrows()
        ],
    }


def compute_trend_forecast(
    df: pd.DataFrame, time_col: str, metric_col: str, horizon: int = 3
) -> dict[str, Any] | None:
    """Dự báo xu hướng ngắn hạn (Linear Trend OLS bằng NumPy) trên chuỗi thời gian >= 4 kỳ."""
    if df.empty or time_col not in df.columns or metric_col not in df.columns:
        return None
    work = df[[time_col, metric_col]].dropna().copy()
    work[metric_col] = pd.to_numeric(work[metric_col], errors="coerce")
    work = work.dropna().sort_values(time_col)
    if len(work) < 4:
        return None

    y = work[metric_col].to_numpy(dtype=float)
    x = np.arange(len(y), dtype=float)
    slope, intercept = np.polyfit(x, y, 1)
    y_pred = slope * x + intercept

    ss_res = float(np.sum((y - y_pred) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = round(max(0.0, 1.0 - ss_res / ss_tot), 3) if ss_tot > 1e-9 else 0.0

    last_val = float(y[-1])
    next_vals = [max(0.0, round(float(slope * (len(y) + i) + intercept), 2)) for i in range(horizon)]
    growth_per_period_pct = round((slope / abs(last_val)) * 100.0, 1) if abs(last_val) > 1e-9 else 0.0
    direction = "up" if slope > 0 else ("down" if slope < 0 else "flat")

    return {
        "time_col": time_col,
        "metric": metric_col,
        "periods_observed": int(len(y)),
        "last_period": str(work[time_col].iloc[-1]),
        "last_value": round(last_val, 2),
        "slope_per_period": round(float(slope), 2),
        "growth_per_period_pct": growth_per_period_pct,
        "direction": direction,
        "r2": r2,
        "next_periods_forecast": next_vals,
    }


def compute_what_if_scenarios(
    df: pd.DataFrame,
    metric_col: str,
    dim_col: str | None = None,
    rate_col: str | None = None,
) -> dict[str, Any] | None:
    """
    What-If Scenario Simulator (100% định lượng bằng Python):
    Mô phỏng ngay 2-3 kịch bản kinh doanh/vận hành từ bảng kết quả SQL thực tế:
    - Mở rộng nhóm dẫn đầu (+10%) vs Nâng nhóm còn lại (+15%)
    - Tăng trưởng đồng đều AOV / Sản lượng (+8%)
    - Cải thiện tỷ lệ lỗi / giao trễ / hủy đơn (-20% tương đối) nếu có cột tỷ lệ.
    """
    if df.empty or metric_col not in df.columns:
        return None
    vals = pd.to_numeric(df[metric_col], errors="coerce").dropna()
    if len(vals) < 2:
        return None
    baseline_total = float(vals.sum())
    if baseline_total <= 0:
        return None

    scenarios: list[dict[str, Any]] = []

    if dim_col and dim_col in df.columns:
        grouped = (
            df.groupby(dim_col, as_index=False)[metric_col]
            .sum()
            .dropna()
            .sort_values(metric_col, ascending=False)
        )
        grouped = grouped[grouped[metric_col] > 0]
        if len(grouped) >= 3:
            top_cnt = max(1, int(round(len(grouped) * 0.2)))
            top_sum = float(grouped.head(top_cnt)[metric_col].sum())
            rest_sum = max(0.0, baseline_total - top_sum)

            uplift_top = round(top_sum * 0.10, 2)
            scenarios.append(
                {
                    "name": f"Mở rộng Top {top_cnt} nhóm dẫn đầu (+10%)",
                    "assumption": f"Tăng +10% trên {top_cnt} nhóm cốt lõi (chiếm {round(top_sum * 100 / baseline_total, 1)}% tổng)",
                    "projected_total": round(baseline_total + uplift_top, 2),
                    "delta_value": uplift_top,
                    "delta_pct": round(uplift_top * 100.0 / baseline_total, 2),
                }
            )
            if rest_sum > 0:
                uplift_rest = round(rest_sum * 0.15, 2)
                scenarios.append(
                    {
                        "name": "Kích cầu nhóm đuôi dài bằng Cross-Sell (+15%)",
                        "assumption": f"Tăng +15% trên {len(grouped) - top_cnt} nhóm còn lại",
                        "projected_total": round(baseline_total + uplift_rest, 2),
                        "delta_value": uplift_rest,
                        "delta_pct": round(uplift_rest * 100.0 / baseline_total, 2),
                    }
                )

    # Kịch bản tối ưu AOV / quy mô tổng thể +8%
    uplift_all = round(baseline_total * 0.08, 2)
    scenarios.append(
        {
            "name": "Tối ưu AOV & tỷ lệ chuyển đổi toàn tệp (+8%)",
            "assumption": f"Nâng +8% giá trị trung bình của {metric_col} trên toàn bộ các kỳ/nhóm",
            "projected_total": round(baseline_total + uplift_all, 2),
            "delta_value": uplift_all,
            "delta_pct": 8.0,
        }
    )

    if rate_col and rate_col in df.columns:
        r_vals = pd.to_numeric(df[rate_col], errors="coerce").dropna()
        if not r_vals.empty and float(r_vals.mean()) > 0:
            avg_r = round(float(r_vals.mean()), 2)
            new_r = round(avg_r * 0.80, 2)
            scenarios.append(
                {
                    "name": f"Tối ưu SLA giảm 20% {rate_col}",
                    "assumption": f"Giảm {rate_col} trung bình từ {avg_r}% xuống {new_r}%",
                    "projected_total": new_r,
                    "delta_value": round(new_r - avg_r, 2),
                    "delta_pct": -20.0,
                }
            )

    return {
        "metric": metric_col,
        "baseline_total": round(baseline_total, 2),
        "scenarios": scenarios[:3],
    }


def run_auto_playbooks(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Tự động phát hiện cấu trúc bảng kết quả SQL và chạy các Python Playbooks phù hợp."""
    if not rows or len(rows) < 2:
        return {}
    df = pd.DataFrame(rows)
    cols = list(df.columns)
    num_cols = [c for c in cols if pd.api.types.is_numeric_dtype(df[c])]
    text_cols = [c for c in cols if c not in num_cols]
    if not num_cols:
        return {}

    primary_metric = next((c for c in num_cols if _AMT_COL_RE.search(c)), num_cols[0])
    rate_col = next((c for c in num_cols if _RATE_COL_RE.search(c)), None)
    time_col = next((c for c in cols if _TIME_COL_RE.search(c)), None)
    cust_col = next((c for c in cols if _CUST_COL_RE.search(c)), None)
    dim_col = next((c for c in text_cols if c != time_col), None)

    out: dict[str, Any] = {}
    if dim_col:
        pareto = compute_pareto_analysis(df, dim_col, primary_metric)
        if pareto:
            out["pareto"] = pareto
    if time_col:
        anom = detect_zscore_anomalies(df, time_col, primary_metric)
        if anom:
            out["anomalies"] = anom
        fc = compute_trend_forecast(df, time_col, primary_metric)
        if fc:
            out["forecast"] = fc
    if cust_col and time_col:
        rfm = compute_rfm_segmentation(df, cust_col, time_col, primary_metric)
        if rfm:
            out["rfm"] = rfm
    what_if = compute_what_if_scenarios(df, primary_metric, dim_col=dim_col, rate_col=rate_col)
    if what_if:
        out["what_if"] = what_if
    return out
