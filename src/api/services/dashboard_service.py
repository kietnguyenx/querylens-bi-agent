# src/api/services/dashboard_service.py
from typing import Any

import yaml

from src.agents.graph import get_engine
from src.api.services.upload_service import get_uploaded_datasets, register_existing_uploads
from src.config import CONFIGS_DIR
from src.connectors.manager import list_connectors, register_all_connectors


def load_registry_fresh() -> dict[str, Any]:
    """Đọc cấu hình metrics_registry.yaml mới nhất để đổi YAML là UI tự cập nhật."""
    path = CONFIGS_DIR / "metrics_registry.yaml"
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _format_metric(val: Any, unit: str = "") -> str:
    if val is None:
        return "—"
    try:
        num = float(val)
        if unit == "%":
            return f"{num:.2f}%".replace(".", ",")
        if abs(num) >= 1_000_000:
            formatted = f"{num / 1_000_000:.2f}M".replace(".", ",")
        elif abs(num) >= 1_000:
            formatted = f"{num:,.0f}".replace(",", ".")
        else:
            formatted = f"{num:.2f}".replace(".", ",")
        return f"{unit} {formatted}".strip() if unit else formatted
    except Exception:
        return str(val)


def _compute_trend_delta(points: list[dict[str, Any]]) -> tuple[str, bool]:
    """Tính % MoM giữa 2 kỳ gần nhất trong chuỗi sparkline."""
    if len(points) < 2:
        return "Gold Mart", True
    prev_val = float(points[-2]["value"] or 0)
    curr_val = float(points[-1]["value"] or 0)
    if prev_val == 0:
        return "Gold Mart", True
    pct = ((curr_val - prev_val) / abs(prev_val)) * 100.0
    sign = "+" if pct >= 0 else ""
    return f"{sign}{pct:.1f}% MoM".replace(".", ","), pct >= 0


def build_dashboard_payload(dataset_id: str = "olist") -> dict[str, Any]:
    register_existing_uploads()
    register_all_connectors()
    registry = load_registry_fresh()
    datasets_cfg = registry.get("datasets", {})
    uploaded_cfg = get_uploaded_datasets()
    connectors_cfg = list_connectors()

    available_datasets = [
        {
            "id": k,
            "name": v.get("name", k),
            "badge": v.get("badge", "Parquet"),
            "subtitle": v.get("subtitle", ""),
            "removable": True,
        }
        for k, v in connectors_cfg.items()
    ] + [
        {
            "id": k,
            "name": v.get("name", k),
            "badge": v.get("badge", "CSV"),
            "subtitle": v.get("subtitle", ""),
            "removable": True,
        }
        for k, v in uploaded_cfg.items()
    ] + [
        {
            "id": k,
            "name": v.get("name", k),
            "badge": v.get("badge", "Parquet"),
            "subtitle": v.get("subtitle", ""),
            "removable": False,
        }
        for k, v in datasets_cfg.items()
    ]

    # Nếu người dùng đang chọn nguồn Enterprise Connector (Multi-Sheet Excel / Postgres / MySQL / SQLite)
    if dataset_id in connectors_cfg:
        cn = connectors_cfg[dataset_id]
        engine = get_engine()
        tables_info = cn.get("tables_info") or {}
        first_tbl = next(iter(tables_info.keys()), "")
        first_info = tables_info.get(first_tbl, {})
        num_cols = first_info.get("numeric_cols", [])
        dim_cols = first_info.get("dim_cols", [])
        total_ms = 0.0

        main_label = "TỔNG BẢN GHI KẾT NỐI"
        main_val = _format_metric(cn.get("row_count", 0))
        trend_points = []
        if first_tbl and num_cols:
            col = num_cols[0]
            main_label = f"TỔNG {col.upper()} ({first_tbl})"
            try:
                df_sum, ms = engine.execute_safe(f'SELECT ROUND(SUM("{col}"), 2) FROM {first_tbl}')
                total_ms += ms
                if not df_sum.empty:
                    main_val = _format_metric(df_sum.iloc[0, 0])
            except Exception:
                pass
            if dim_cols:
                dcol = dim_cols[0]
                try:
                    df_t, ms = engine.execute_safe(
                        f'SELECT CAST("{dcol}" AS VARCHAR) AS lbl, ROUND(SUM("{col}"), 2) AS v '
                        f'FROM {first_tbl} GROUP BY 1 ORDER BY 2 DESC LIMIT 6'
                    )
                    total_ms += ms
                    trend_points = [
                        {"label": str(r.iloc[0])[:10], "value": float(r.iloc[1] or 0)}
                        for _, r in df_t.iterrows()
                    ]
                except Exception:
                    pass

        pii_cnt = len(cn.get("pii_columns") or {})
        return {
            "dataset": dataset_id,
            "latency_ms": round(total_ms, 1),
            "available_datasets": available_datasets,
            "hero": {
                "line1": f"Phân tích & Hoạch định: {cn['name']}.",
                "highlight": "SQL kiểm định & Chiến lược",
                "line2": "từ dữ liệu doanh nghiệp.",
                "placeholder": f"Hỏi số liệu hoặc yêu cầu đề xuất chiến lược Marketing trên {len(tables_info)} bảng đã kết nối...",
            },
            "sample_questions": cn.get("sample_questions", []),
            "kpis": {
                "main": {
                    "label": main_label,
                    "value": main_val,
                    "delta": f"{cn.get('badge', 'DB')} Read-Only",
                    "delta_positive": True,
                    "trend": trend_points,
                },
                "sec1": {
                    "label": "SỐ BẢNG ĐÃ ĐỒNG BỘ",
                    "value": str(len(tables_info)),
                    "delta": f"{_format_metric(cn.get('row_count', 0))} dòng",
                    "delta_positive": True,
                    "bar_pct": min(100, max(25, len(tables_info) * 18)),
                    "bar_color": "pine",
                },
                "sec2": {
                    "label": "CỘT PII TỰ ĐỘNG KHÓA",
                    "value": str(pii_cnt),
                    "delta": "Auto-PII Guard",
                    "delta_positive": True,
                    "bar_pct": min(100, max(15, pii_cnt * 20)),
                    "bar_color": "pine" if pii_cnt == 0 else "vermilion",
                },
            },
        }

    # Nếu người dùng đang chọn một bộ dữ liệu vừa upload (.csv / .parquet)
    if dataset_id in uploaded_cfg:
        up = uploaded_cfg[dataset_id]
        engine = get_engine()
        total_ms = 0.0
        num_cols = up.get("numeric_cols", [])
        dim_cols = up.get("dim_cols", [])

        main_label = "TỔNG SỐ DÒNG DỮ LIỆU"
        main_val = _format_metric(up.get("row_count", 0))
        trend_points = []

        if num_cols:
            col = num_cols[0]
            main_label = f"TỔNG {col.upper()}"
            try:
                df_sum, ms = engine.execute_safe(f'SELECT ROUND(SUM("{col}"), 2) FROM {dataset_id}')
                total_ms += ms
                if not df_sum.empty:
                    main_val = _format_metric(df_sum.iloc[0, 0])
            except Exception:
                pass
            if dim_cols:
                dcol = dim_cols[0]
                try:
                    df_t, ms = engine.execute_safe(
                        f'SELECT CAST("{dcol}" AS VARCHAR) AS lbl, ROUND(SUM("{col}"), 2) AS v '
                        f'FROM {dataset_id} GROUP BY 1 ORDER BY 2 DESC LIMIT 6'
                    )
                    total_ms += ms
                    trend_points = [
                        {"label": str(r.iloc[0])[:10], "value": float(r.iloc[1] or 0)}
                        for _, r in df_t.iterrows()
                    ]
                except Exception:
                    pass

        return {
            "dataset": dataset_id,
            "latency_ms": round(total_ms, 1),
            "available_datasets": available_datasets,
            "hero": {
                "line1": f"Phân tích dữ liệu {up['name'].replace(' (Uploaded)', '')}.",
                "highlight": "SQL chuẩn kiểm định",
                "line2": "& biểu đồ Plotly tức thì.",
                "placeholder": f"Đặt câu hỏi cho bảng {dataset_id}... (VD: {up['sample_questions'][0]['query'] if up.get('sample_questions') else 'Xem 10 dòng đầu'})",
            },
            "sample_questions": up.get("sample_questions", []),
            "kpis": {
                "main": {
                    "label": main_label,
                    "value": main_val,
                    "delta": "Uploaded Parquet",
                    "delta_positive": True,
                    "trend": trend_points,
                },
                "sec1": {
                    "label": "TỔNG SỐ BẢN GHI",
                    "value": _format_metric(up.get("row_count", 0)),
                    "delta": "DuckDB View",
                    "delta_positive": True,
                    "bar_pct": 85,
                    "bar_color": "pine",
                },
                "sec2": {
                    "label": "SỐ CỘT SCHEMA",
                    "value": str(len(up.get("columns", []))),
                    "delta": f"{len(num_cols)} cột số",
                    "delta_positive": True,
                    "bar_pct": min(100, max(20, len(up.get("columns", [])) * 8)),
                    "bar_color": "pine",
                },
            },
        }

    if dataset_id not in datasets_cfg:
        dataset_id = next(iter(datasets_cfg.keys()), "olist")

    ds = datasets_cfg.get(dataset_id, {})
    kpis_cfg = ds.get("dashboard_kpis", {})
    engine = get_engine()

    total_latency_ms = 0.0

    def run_scalar(sql: str | None) -> Any:
        nonlocal total_latency_ms
        if not sql:
            return None
        try:
            df, ms = engine.execute_safe(sql)
            total_latency_ms += ms
            return None if df.empty else df.iloc[0, 0]
        except Exception:
            return None

    # 1. Main KPI + Sparkline Trend
    main_cfg = kpis_cfg.get("main", {})
    if "static_value" in main_cfg:
        main_val = main_cfg["static_value"]
        trend_points = main_cfg.get("static_trend", [])
        main_delta = main_cfg.get("static_delta", "Demo")
        main_pos = bool(main_cfg.get("delta_positive", True))
    else:
        raw_main = run_scalar(main_cfg.get("sql"))
        main_val = _format_metric(raw_main, main_cfg.get("unit", ""))
        trend_points = []
        if main_cfg.get("trend_sql"):
            try:
                df_t, ms = engine.execute_safe(main_cfg["trend_sql"])
                total_latency_ms += ms
                df_t = df_t.iloc[::-1]
                trend_points = [
                    {"label": str(r.iloc[0]), "value": float(r.iloc[1] or 0)}
                    for _, r in df_t.iterrows()
                ]
            except Exception:
                trend_points = []
        main_delta, main_pos = _compute_trend_delta(trend_points)

    # 2. Secondary KPIs
    def build_sec(cfg: dict[str, Any], default_label: str) -> dict[str, Any]:
        if "static_value" in cfg:
            val = cfg["static_value"]
            delta = cfg.get("static_delta", "Demo")
            pos = bool(cfg.get("delta_positive", True))
        else:
            val = _format_metric(run_scalar(cfg.get("sql")), cfg.get("unit", ""))
            delta = "Live DuckDB"
            pos = cfg.get("bar_color", "pine") == "pine"
        return {
            "label": cfg.get("label", default_label),
            "value": val,
            "delta": delta,
            "delta_positive": pos,
            "bar_pct": int(cfg.get("bar_pct", 65)),
            "bar_color": cfg.get("bar_color", "pine"),
        }

    sec1 = build_sec(kpis_cfg.get("sec1", {}), "CHỈ SỐ PHỤ 1")
    sec2 = build_sec(kpis_cfg.get("sec2", {}), "CHỈ SỐ PHỤ 2")

    return {
        "dataset": dataset_id,
        "latency_ms": round(total_latency_ms, 1),
        "available_datasets": available_datasets,
        "hero": {
            "line1": ds.get("hero_line1", "Hỏi trực tiếp dữ liệu của bạn."),
            "highlight": ds.get("hero_highlight", "SQL chuẩn kiểm định"),
            "line2": ds.get("hero_line2", "& báo cáo tức thì."),
            "placeholder": ds.get("placeholder", "Nhập câu hỏi phân tích dữ liệu..."),
        },
        "sample_questions": ds.get("sample_questions", []),
        "kpis": {
            "main": {
                "label": main_cfg.get("label", "CHỈ SỐ CHÍNH"),
                "value": main_val,
                "delta": main_delta,
                "delta_positive": main_pos,
                "trend": trend_points,
            },
            "sec1": sec1,
            "sec2": sec2,
        },
    }
