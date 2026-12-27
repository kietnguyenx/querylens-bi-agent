# src/connectors/manager.py
"""
Universal Enterprise Data Connector Hub (Plug-and-Play).
Hỗ trợ cắm trực tiếp nguồn dữ liệu doanh nghiệp ở chế độ READ_ONLY thông qua DuckDB:
- File phòng ban: .csv, .parquet, và Excel .xlsx nhiều sheet (hỗ trợ tên cột tiếng Việt có dấu).
- Google Sheets: Dán link Google Sheets (public/anyone-with-link) -> đồng bộ thành Parquet ZSTD.
- Cơ sở dữ liệu thật: PostgreSQL, MySQL, SQLite (READ_ONLY ATTACH -> tự quét schema + Auto-PII).
- Defense-in-Depth: Khóa cột PII ngay tại tầng DuckDB View (`EXCLUDE`) chống lọt kể cả với `SELECT *`.
"""
import json
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

from src.agents.graph import get_engine
from src.config import DATA_DIR
from src.guardrails.pii_detector import detect_pii_columns
from src.olap.schema_linker import profile_table_columns

CONNECTORS_DIR = DATA_DIR / "uploads"
CONNECTORS_REG_PATH = CONNECTORS_DIR / "connectors_registry.json"
ALLOWED_DB_TYPES = {"postgres", "mysql", "sqlite"}
_NUMERIC_TYPES = ("INT", "BIGINT", "SMALLINT", "TINYINT", "DOUBLE", "FLOAT", "DECIMAL", "HUGEINT")
_GSHEET_ID_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]+)")
_GSHEET_GID_RE = re.compile(r"[?&#]gid=([0-9]+)")


def _slug(text: str, max_len: int = 28) -> str:
    """Chuẩn hóa tiếng Việt có dấu sang ASCII SQL-safe identifier (VD: 'Ngày đặt' -> 'ngay_dat')."""
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    return s[:max_len] or "col"


def _dedupe_columns(raw_cols: list[Any]) -> list[str]:
    """Đảm bảo không bao giờ trùng tên cột sau khi chuẩn hóa tiếng Việt sang ASCII."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for raw in raw_cols:
        base = _slug(str(raw), 40)
        if base not in seen:
            seen[base] = 1
            out.append(base)
        else:
            seen[base] += 1
            out.append(f"{base}_{seen[base]}")
    return out


def _load_connectors() -> dict[str, dict[str, Any]]:
    if not CONNECTORS_REG_PATH.exists():
        return {}
    try:
        return json.loads(CONNECTORS_REG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_connectors(reg: dict[str, dict[str, Any]]) -> None:
    CONNECTORS_DIR.mkdir(parents=True, exist_ok=True)
    CONNECTORS_REG_PATH.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")


def list_connectors() -> dict[str, dict[str, Any]]:
    return _load_connectors()


def get_dynamic_allowed_tables() -> set[str]:
    """Trả về toàn bộ tên bảng thuộc các nguồn doanh nghiệp đã kết nối/upload."""
    tables: set[str] = set()
    for meta in _load_connectors().values():
        for t in meta.get("tables", []):
            tables.add(t.lower())
    return tables


def get_dynamic_pii_columns() -> set[str]:
    """Trả về toàn bộ tên cột PII được Auto-PII phát hiện trên các nguồn doanh nghiệp."""
    pii: set[str] = set()
    for meta in _load_connectors().values():
        for col in meta.get("pii_columns", {}).keys():
            pii.add(col.lower())
    return pii


def register_all_connectors() -> None:
    """Nạp lại các View Parquet từ Excel/Google Sheets đã kết nối (giữ View-Level PII Masking)."""
    reg = _load_connectors()
    if not reg:
        return
    engine = get_engine()
    for meta in reg.values():
        tables_info = meta.get("tables_info") or {}
        for tname, p_str in (meta.get("table_parquet_map") or {}).items():
            p_path = Path(p_str)
            if p_path.exists():
                t_pii = list((tables_info.get(tname, {}).get("pii_columns") or {}).keys())
                engine.register_parquet_view(tname, p_path.as_posix(), exclude_columns=t_pii or None)


def delete_connector(conn_id: str) -> bool:
    """Gỡ nguồn dữ liệu doanh nghiệp: xóa DuckDB Views, DETACH DB alias (nếu có), xóa file Parquet."""
    reg = _load_connectors()
    meta = reg.pop(conn_id, None)
    if meta is None:
        return False

    engine = get_engine()
    for tname in meta.get("tables", []):
        engine.drop_view(tname)

    alias = meta.get("db_alias")
    if alias:
        cur = engine.cursor()
        try:
            cur.execute(f"DETACH IF EXISTS {alias}")
        except Exception:
            pass
        finally:
            cur.close()

    for p_str in (meta.get("table_parquet_map") or {}).values():
        Path(p_str).unlink(missing_ok=True)

    _save_connectors(reg)
    return True


def _build_samples_for_tables(
    tables_info: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not tables_info:
        return []
    first_tbl = next(iter(tables_info.keys()))
    info = tables_info[first_tbl]
    num_cols = info.get("numeric_cols", [])
    dim_cols = info.get("dim_cols", [])

    samples: list[dict[str, Any]] = [
        {
            "label": f"Tổng quan {first_tbl}",
            "query": f"Xem 10 dòng đầu tiên của bảng {first_tbl}",
            "variants": [
                f"Xem 10 dòng đầu tiên của bảng {first_tbl}",
                f"Đếm tổng số bản ghi và thống kê cơ bản của bảng {first_tbl}",
            ],
        },
    ]
    if dim_cols and num_cols:
        samples.append(
            {
                "label": f"Top {dim_cols[0]} theo {num_cols[0]}",
                "query": f"Top 10 {dim_cols[0]} có tổng {num_cols[0]} cao nhất trong bảng {first_tbl}",
                "variants": [
                    f"Top 10 {dim_cols[0]} có tổng {num_cols[0]} cao nhất trong bảng {first_tbl}",
                    f"Top 5 {dim_cols[0]} có giá trị trung bình {num_cols[0]} cao nhất trong bảng {first_tbl}",
                    f"So sánh phân bố {num_cols[0]} theo từng nhóm {dim_cols[0]} trong bảng {first_tbl}",
                ],
            }
        )
        samples.append(
            {
                "label": f"Chiến lược từ {first_tbl}",
                "query": f"Phân tích đóng góp {num_cols[0]} theo {dim_cols[0]} trong {first_tbl} và đề xuất chiến lược marketing tối ưu",
                "variants": [
                    f"Phân tích đóng góp {num_cols[0]} theo {dim_cols[0]} trong {first_tbl} và đề xuất chiến lược marketing tối ưu",
                    f"Tìm các nhóm {dim_cols[0]} yếu nhất theo {num_cols[0]} trong {first_tbl} và đề xuất kế hoạch cải thiện",
                ],
            }
        )
    elif num_cols:
        samples.append(
            {
                "label": f"Thống kê {num_cols[0]}",
                "query": f"Tính tổng, trung bình, lớn nhất và nhỏ nhất của {num_cols[0]} trong {first_tbl}",
                "variants": [
                    f"Tính tổng, trung bình, lớn nhất và nhỏ nhất của {num_cols[0]} trong {first_tbl}",
                    f"Xem 10 bản ghi có {num_cols[0]} cao nhất trong bảng {first_tbl}",
                ],
            }
        )
    return samples[:3]


def _register_dataframe_as_table(
    engine: Any, df: pd.DataFrame, tname: str
) -> tuple[str, dict[str, Any], dict[str, str]]:
    """Lưu DataFrame -> Parquet ZSTD, phát hiện Auto-PII, khóa PII tại View và chạy Value Profiling."""
    work = df.copy()
    work.columns = _dedupe_columns(list(work.columns))
    p_path = CONNECTORS_DIR / f"{tname}.parquet"
    work.to_parquet(p_path, index=False, compression="zstd")

    # Bước 1: Tạo View tạm đọc đủ cột để phát hiện PII
    engine.register_parquet_view(tname, p_path.as_posix())
    cur = engine.cursor()
    try:
        desc = cur.execute(f"DESCRIBE {tname}").fetchall()
    finally:
        cur.close()

    cols = [{"name": r[0], "type": r[1]} for r in desc]
    pii = detect_pii_columns([c["name"] for c in cols])
    safe_cols = [c for c in cols if c["name"].lower() not in pii]

    # Bước 2: Defense-in-Depth View-Level PII Masking (chặn cả SELECT *)
    if pii and safe_cols:
        engine.register_parquet_view(tname, p_path.as_posix(), exclude_columns=list(pii.keys()))

    col_profiles = profile_table_columns(engine.conn, tname, safe_cols, pii_columns=set(pii.keys()))
    num_cols = [
        c["name"]
        for c in safe_cols
        if any(t in c["type"].upper() for t in _NUMERIC_TYPES)
    ]
    dim_cols = [c["name"] for c in safe_cols if c["name"] not in num_cols]

    info = {
        "row_count": int(len(work)),
        "columns": cols,
        "pii_columns": pii,
        "column_profiles": col_profiles,
        "numeric_cols": num_cols,
        "dim_cols": dim_cols,
    }
    return str(p_path), info, pii


def ingest_excel_workbook(filename: str, content: bytes) -> dict[str, Any]:
    """Đọc toàn bộ các sheet của file Excel .xlsx -> lưu từng sheet thành Parquet ZSTD + DuckDB View."""
    CONNECTORS_DIR.mkdir(parents=True, exist_ok=True)
    wb_slug = _slug(Path(filename).stem, 20)
    conn_id = f"conn_{wb_slug}"

    sheets: dict[str, pd.DataFrame] = pd.read_excel(BytesIO(content), sheet_name=None)
    if not sheets:
        raise ValueError("File Excel không có sheet dữ liệu nào.")

    engine = get_engine()
    table_parquet_map: dict[str, str] = {}
    tables_info: dict[str, dict[str, Any]] = {}
    all_pii: dict[str, str] = {}
    total_rows = 0

    for sheet_name, df in sheets.items():
        if df.empty:
            continue
        tname = f"user_{wb_slug}_{_slug(str(sheet_name), 18)}"
        p_str, info, pii = _register_dataframe_as_table(engine, df, tname)
        table_parquet_map[tname] = p_str
        tables_info[tname] = info
        all_pii.update(pii)
        total_rows += info["row_count"]

    if not tables_info:
        raise ValueError("Tất cả các sheet trong file Excel đều rỗng.")

    meta = {
        "id": conn_id,
        "source_type": "excel",
        "name": f"{Path(filename).stem} (Excel • {len(tables_info)} sheets)",
        "badge": "XLSX",
        "subtitle": f"{len(tables_info)} bảng • {total_rows:,} dòng • Auto-PII: {len(all_pii)} cột",
        "tables": list(tables_info.keys()),
        "table_parquet_map": table_parquet_map,
        "tables_info": tables_info,
        "pii_columns": all_pii,
        "row_count": total_rows,
        "sample_questions": _build_samples_for_tables(tables_info),
    }

    reg = _load_connectors()
    reg[conn_id] = meta
    _save_connectors(reg)
    return meta


def parse_google_sheet_csv_url(sheet_url: str) -> str:
    """Chuyển link Google Sheets chuẩn sang link xuất CSV Read-Only."""
    url = (sheet_url or "").strip()
    m_id = _GSHEET_ID_RE.search(url)
    if not m_id:
        raise ValueError("Link Google Sheets không hợp lệ (cần dạng https://docs.google.com/spreadsheets/d/<ID>/...).")
    sheet_id = m_id.group(1)
    m_gid = _GSHEET_GID_RE.search(url)
    gid = m_gid.group(1) if m_gid else "0"
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"


def connect_google_sheet(name: str, sheet_url: str) -> dict[str, Any]:
    """
    Tải trực tiếp Google Sheet (chế độ chia sẻ 'Bất kỳ ai có liên kết đều có thể xem')
    -> lưu Parquet ZSTD + khóa Auto-PII ở tầng View + Value Profiling.
    """
    CONNECTORS_DIR.mkdir(parents=True, exist_ok=True)
    csv_url = parse_google_sheet_csv_url(sheet_url)
    resp = httpx.get(csv_url, follow_redirects=True, timeout=15.0)
    if resp.status_code != 200 or not resp.content:
        raise ValueError(
            f"Không thể tải Google Sheet (HTTP {resp.status_code}). "
            "Hãy đảm bảo Sheet đã bật chia sẻ 'Bất kỳ ai có liên kết đều có thể xem'."
        )

    df = pd.read_csv(BytesIO(resp.content))
    if df.empty:
        raise ValueError("Google Sheet không có dòng dữ liệu nào.")

    slug_name = _slug(name, 20)
    conn_id = f"conn_gs_{slug_name}"
    tname = f"gsheet_{slug_name}"

    engine = get_engine()
    p_str, info, pii = _register_dataframe_as_table(engine, df, tname)
    tables_info = {tname: info}

    meta = {
        "id": conn_id,
        "source_type": "gsheet",
        "name": f"{name} (Google Sheets)",
        "badge": "GSHEET",
        "subtitle": f"1 bảng • {info['row_count']:,} dòng • Auto-PII: {len(pii)} cột",
        "tables": [tname],
        "table_parquet_map": {tname: p_str},
        "tables_info": tables_info,
        "pii_columns": pii,
        "row_count": info["row_count"],
        "sample_questions": _build_samples_for_tables(tables_info),
    }

    reg = _load_connectors()
    reg[conn_id] = meta
    _save_connectors(reg)
    return meta


def attach_external_database(name: str, db_type: str, connection_uri: str) -> dict[str, Any]:
    """
    Kết nối Read-Only tới PostgreSQL / MySQL / SQLite của doanh nghiệp qua DuckDB ATTACH.
    Tự động tạo view `ext_<alias>_<table>` với View-Level PII Masking (`EXCLUDE`),
    quét schema và chạy Column Value Profiling.
    """
    dtype = (db_type or "").lower().strip()
    if dtype not in ALLOWED_DB_TYPES:
        raise ValueError(f"Chỉ hỗ trợ db_type trong {sorted(ALLOWED_DB_TYPES)}.")
    uri = (connection_uri or "").strip()
    if not uri:
        raise ValueError("Chuỗi kết nối (connection_uri) không được để trống.")
    if "'" in uri or ";" in uri:
        raise ValueError("Chuỗi kết nối chứa ký tự không hợp lệ.")

    alias = f"db_{_slug(name, 16)}"
    conn_id = f"conn_{alias}"
    engine = get_engine()

    cur = engine.cursor()
    tables_info: dict[str, dict[str, Any]] = {}
    all_pii: dict[str, str] = {}
    total_rows = 0
    try:
        # Cho phép kết nối lại sạch sẽ nếu cùng tên nguồn
        cur.execute(f"DETACH IF EXISTS {alias}")
        if dtype == "postgres":
            cur.execute("INSTALL postgres; LOAD postgres;")
            cur.execute(f"ATTACH '{uri}' AS {alias} (TYPE POSTGRES, READ_ONLY)")
        elif dtype == "mysql":
            cur.execute("INSTALL mysql; LOAD mysql;")
            cur.execute(f"ATTACH '{uri}' AS {alias} (TYPE MYSQL, READ_ONLY)")
        else:
            p = Path(uri)
            if not p.exists():
                raise ValueError(f"Không tìm thấy file SQLite: {uri}")
            cur.execute(f"ATTACH '{p.as_posix()}' AS {alias} (TYPE SQLITE, READ_ONLY)")

        raw_tables = [r[0] for r in cur.execute(f"SHOW TABLES FROM {alias}").fetchall()]
        if not raw_tables:
            raise ValueError("Không tìm thấy bảng nào trong cơ sở dữ liệu vừa kết nối.")

        for raw_t in raw_tables[:40]:  # Giới hạn an toàn tối đa 40 bảng/kết nối
            safe_t = _slug(raw_t, 28)
            view_name = f"ext_{_slug(name, 12)}_{safe_t}"
            cur.execute(f'CREATE OR REPLACE VIEW {view_name} AS SELECT * FROM {alias}."{raw_t}"')
            desc = cur.execute(f"DESCRIBE {view_name}").fetchall()
            cols = [{"name": r[0], "type": r[1]} for r in desc]
            pii = detect_pii_columns([c["name"] for c in cols])
            all_pii.update(pii)

            safe_cols = [c for c in cols if c["name"].lower() not in pii]
            # Defense-in-Depth: Khóa cột PII ngay tại tầng View cho DB ngoài
            if pii and safe_cols:
                safe_excl = ", ".join(f'"{c.replace(chr(34), "")}"' for c in pii.keys())
                cur.execute(
                    f'CREATE OR REPLACE VIEW {view_name} AS '
                    f'SELECT * EXCLUDE ({safe_excl}) FROM {alias}."{raw_t}"'
                )

            row_cnt = int(cur.execute(f"SELECT COUNT(*) FROM {view_name}").fetchone()[0])
            total_rows += row_cnt
            col_profiles = profile_table_columns(
                engine.conn, view_name, safe_cols, pii_columns=set(pii.keys())
            )
            num_cols = [
                c["name"]
                for c in safe_cols
                if any(t in c["type"].upper() for t in _NUMERIC_TYPES)
            ]
            dim_cols = [c["name"] for c in safe_cols if c["name"] not in num_cols]
            tables_info[view_name] = {
                "row_count": row_cnt,
                "columns": cols,
                "pii_columns": pii,
                "column_profiles": col_profiles,
                "numeric_cols": num_cols,
                "dim_cols": dim_cols,
            }
    finally:
        cur.close()

    meta = {
        "id": conn_id,
        "source_type": dtype,
        "db_alias": alias,
        "name": f"{name} ({dtype.upper()} Read-Only)",
        "badge": dtype.upper(),
        "subtitle": f"{len(tables_info)} bảng • {total_rows:,} dòng • Auto-PII: {len(all_pii)} cột",
        "tables": list(tables_info.keys()),
        "table_parquet_map": {},
        "tables_info": tables_info,
        "pii_columns": all_pii,
        "row_count": total_rows,
        "sample_questions": _build_samples_for_tables(tables_info),
    }

    reg = _load_connectors()
    reg[conn_id] = meta
    _save_connectors(reg)
    return meta
