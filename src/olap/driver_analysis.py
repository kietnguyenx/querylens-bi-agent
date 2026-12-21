# src/olap/driver_analysis.py
import pandas as pd


def compute_driver_breakdown(
    df_current: pd.DataFrame,
    df_previous: pd.DataFrame,
    dim_col: str = "category_name",
    metric_col: str = "net_revenue",
    top_n: int = 5,
) -> dict:
    """
    Tính chính xác mức độ đóng góp (%) của từng nhóm đối tượng vào biến động tổng thể.
    Tuyệt đối không để LLM tự nhẩm tính toán.
    """
    if df_current.empty or df_previous.empty:
        return {"total_delta": 0.0, "pct_change": 0.0, "top_drivers": []}

    cur = df_current.groupby(dim_col, as_index=False)[metric_col].sum().rename(columns={metric_col: "current"})
    prev = df_previous.groupby(dim_col, as_index=False)[metric_col].sum().rename(columns={metric_col: "previous"})
    merged = pd.merge(cur, prev, on=dim_col, how="outer").fillna(0.0)

    merged["delta"] = merged["current"] - merged["previous"]
    total_cur = float(merged["current"].sum())
    total_prev = float(merged["previous"].sum())
    total_delta = total_cur - total_prev
    pct_change = round((total_delta / total_prev) * 100, 2) if total_prev != 0 else 0.0

    # Tính % đóng góp vào tổng biến động
    if total_delta != 0:
        merged["contribution_pct"] = (merged["delta"] / abs(total_delta) * 100).round(2)
    else:
        merged["contribution_pct"] = 0.0

    # Sắp xếp theo độ lớn tác động (tuyệt đối)
    merged["abs_delta"] = merged["delta"].abs()
    top_df = merged.sort_values("abs_delta", ascending=False).head(top_n)

    drivers = [
        {
            dim_col: row[dim_col],
            "previous": round(float(row["previous"]), 2),
            "current": round(float(row["current"]), 2),
            "delta": round(float(row["delta"]), 2),
            "contribution_pct": float(row["contribution_pct"]),
        }
        for _, row in top_df.iterrows()
    ]

    return {
        "total_previous": round(total_prev, 2),
        "total_current": round(total_cur, 2),
        "total_delta": round(total_delta, 2),
        "pct_change": pct_change,
        "top_drivers": drivers,
    }
