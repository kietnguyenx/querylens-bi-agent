# src/api/services/upload_service.py
"""
Bring-Your-Own-Data Upload Service (.csv / .parquet -> Parquet ZSTD + DuckDB Read-Only View).
Cho phép người dùng kéo thả file dữ liệu bất kỳ vào UI để hỏi đáp SQL + vẽ biểu đồ Plotly
mà vẫn đi qua trọn vẹn 3 lớp Guardrails (0-Token, sqlglot AST Allowlist động, EXPLAIN).
"""
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from src.agents.graph import get_engine
from src.config import DATA_DIR
from src.guardrails.pii_detector import detect_pii_columns
from src.olap.schema_linker import profile_table_columns

UPLOADS_DIR = DATA_DIR / "uploads"
REGISTRY_PATH = UPLOADS_DIR / "registry.json"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
ALLOWED_EXTENSIONS = {".csv", ".parquet", ".xlsx"}

_NUMERIC_TYPES = ("INT", "BIGINT", "SMALLINT", "TINYINT", "DOUBLE", "FLOAT", "DECIMAL", "HUGEINT")


def _ascii_slug(text: str, max_len: int = 36) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")
    return s[:max_len] or "dataset"


def _slugify_table_name(filename: str) -> str:
    return f"user_{_ascii_slug(Path(filename).stem, 36)}"


def _load_registry() -> dict[str, dict[str, Any]]:
    if not REGISTRY_PATH.exists():
        return {}
    try:
        return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_registry(reg: dict[str, dict[str, Any]]) -> None:
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")


def get_uploaded_datasets() -> dict[str, dict[str, Any]]:
    return _load_registry()


def get_uploaded_table_names() -> set[str]:
    """Trả về tập tên bảng user_* đã upload hợp lệ để AST Validator tự động cho phép."""
    return set(_load_registry().keys())


def register_existing_uploads() -> None:
    """Đăng ký lại toàn bộ View Parquet đã upload vào DuckDB in-memory (giữ nguyên View-Level PII Masking)."""
    reg = _load_registry()
    if not reg:
        return
    engine = get_engine()
    for table_name, meta in reg.items():
        p_path = Path(meta.get("parquet_path", ""))
        if p_path.exists():
            pii_cols = list((meta.get("pii_columns") or {}).keys())
            engine.register_parquet_view(table_name, p_path.as_posix(), exclude_columns=pii_cols or None)


def delete_uploaded_dataset(dataset_id: str) -> bool:
    """Gỡ bỏ một bộ dữ liệu đã upload (xóa DuckDB View, file Parquet và metadata)."""
    reg = _load_registry()
    meta = reg.pop(dataset_id, None)
    if meta is None:
        return False
    engine = get_engine()
    engine.drop_view(dataset_id)
    p_path = Path(meta.get("parquet_path", ""))
    if p_path.exists():
        p_path.unlink(missing_ok=True)
    _save_registry(reg)
    return True


def ingest_uploaded_file(filename: str, content: bytes) -> dict[str, Any]:
    """Validate, convert sang Parquet ZSTD, tạo DuckDB View và tự sinh Schema + Auto-PII + KPI metadata."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Chỉ hỗ trợ định dạng .csv, .xlsx hoặc .parquet.")
    if not content:
        raise ValueError("File tải lên đang rỗng.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("Kích thước file vượt quá giới hạn 25 MB.")

    # File Excel nhiều sheet -> ủy quyền cho Universal Connector Manager
    if ext == ".xlsx":
        from src.connectors.manager import ingest_excel_workbook

        return ingest_excel_workbook(filename, content)

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    table_name = _slugify_table_name(filename)
    parquet_path = UPLOADS_DIR / f"{table_name}.parquet"

    engine = get_engine()
    cur = engine.cursor()
    try:
        if ext == ".csv":
            tmp_csv = UPLOADS_DIR / f"{table_name}_raw.csv"
            tmp_csv.write_bytes(content)
            try:
                cur.execute(
                    f"COPY (SELECT * FROM read_csv_auto('{tmp_csv.as_posix()}', ignore_errors=true)) "
                    f"TO '{parquet_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
                )
            finally:
                tmp_csv.unlink(missing_ok=True)
        else:
            parquet_path.write_bytes(content)

        # Tạo View tạm để đọc đủ schema & phát hiện Auto-PII
        engine.register_parquet_view(table_name, parquet_path.as_posix())

        desc_rows = cur.execute(f"DESCRIBE {table_name}").fetchall()
        columns = [{"name": r[0], "type": r[1]} for r in desc_rows]
        row_count = int(cur.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
    finally:
        cur.close()

    pii_columns = detect_pii_columns([c["name"] for c in columns])
    safe_columns = [c for c in columns if c["name"].lower() not in pii_columns]

    # Defense-in-Depth: Khóa cột PII ngay tại DuckDB View (chống lọt cả khi chạy SELECT *)
    if pii_columns and safe_columns:
        engine.register_parquet_view(
            table_name, parquet_path.as_posix(), exclude_columns=list(pii_columns.keys())
        )

    col_profiles = profile_table_columns(
        engine.conn, table_name, safe_columns, pii_columns=set(pii_columns.keys())
    )

    numeric_cols = [
        c["name"] for c in safe_columns if any(t in c["type"].upper() for t in _NUMERIC_TYPES)
    ]
    dim_cols = [c["name"] for c in safe_columns if c["name"] not in numeric_cols]

    # Tạo Schema Summary cho SQL Agent Prompt (đã loại sạch PII & kèm giá trị mẫu Value Profiling)
    col_defs = ", ".join(
        f"{c['name']} {c['type']} {col_profiles[c['name']]}" if c["name"] in col_profiles else f"{c['name']} {c['type']}"
        for c in safe_columns
    )
    schema_summary = (
        f"BẢNG DỮ LIỆU NGƯỜI DÙNG VỪA TẢI LÊN (DUCKDB — ĐÃ ẨN {len(pii_columns)} CỘT PII & KÈM GIÁ TRỊ MẪU):\n"
        f"1. {table_name} ({col_defs})\n"
        f"Tổng số dòng: {row_count:,}. Chỉ dùng duy nhất bảng `{table_name}` và các cột liệt kê ở trên."
    )

    # Tự sinh 3 nhóm câu hỏi gợi ý xoay vòng thông minh theo đúng tên cột của file vừa upload
    samples: list[dict[str, Any]] = [
        {
            "label": f"Tổng quan ({table_name})",
            "query": f"Xem 10 dòng đầu tiên của bảng {table_name}",
            "variants": [
                f"Xem 10 dòng đầu tiên của bảng {table_name}",
                f"Đếm tổng số bản ghi hiện có trong bảng {table_name}",
            ],
        }
    ]
    if dim_cols and numeric_cols:
        samples.append(
            {
                "label": f"Top {dim_cols[0]} theo {numeric_cols[0]}",
                "query": f"Top 10 {dim_cols[0]} có tổng {numeric_cols[0]} cao nhất trong bảng {table_name}",
                "variants": [
                    f"Top 10 {dim_cols[0]} có tổng {numeric_cols[0]} cao nhất trong bảng {table_name}",
                    f"Phân tích đóng góp {numeric_cols[0]} theo {dim_cols[0]} trong bảng {table_name} và đề xuất chiến lược marketing",
                ],
            }
        )
    if numeric_cols:
        samples.append(
            {
                "label": f"Thống kê {numeric_cols[0]}",
                "query": f"Tính tổng, trung bình, lớn nhất và nhỏ nhất của cột {numeric_cols[0]} trong bảng {table_name}",
                "variants": [
                    f"Tính tổng, trung bình, lớn nhất và nhỏ nhất của cột {numeric_cols[0]} trong bảng {table_name}",
                    f"Liệt kê 10 dòng có giá trị {numeric_cols[0]} cao nhất trong bảng {table_name}",
                ],
            }
        )
    elif dim_cols:
        samples.append(
            {
                "label": f"Phân bố {dim_cols[0]}",
                "query": f"Thống kê số lượng dòng theo từng nhóm {dim_cols[0]} trong bảng {table_name}",
                "variants": [
                    f"Thống kê số lượng dòng theo từng nhóm {dim_cols[0]} trong bảng {table_name}",
                ],
            }
        )

    meta = {
        "id": table_name,
        "name": f"{Path(filename).stem} (Uploaded)",
        "badge": ext.lstrip(".").upper(),
        "subtitle": f"{row_count:,} dòng • {len(columns)} cột • Auto-PII: {len(pii_columns)}",
        "parquet_path": str(parquet_path),
        "row_count": row_count,
        "columns": columns,
        "column_profiles": col_profiles,
        "pii_columns": pii_columns,
        "numeric_cols": numeric_cols,
        "dim_cols": dim_cols,
        "schema_summary": schema_summary,
        "sample_questions": samples[:3],
    }

    reg = _load_registry()
    reg[table_name] = meta
    _save_registry(reg)
    return meta
