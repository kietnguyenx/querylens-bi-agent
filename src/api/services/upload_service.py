# src/api/services/upload_service.py
"""
Bring-Your-Own-Data Upload Service (.csv / .parquet -> Parquet ZSTD + DuckDB Read-Only View).
Cho phép người dùng kéo thả file dữ liệu bất kỳ vào UI để hỏi đáp SQL + vẽ biểu đồ Plotly
mà vẫn đi qua trọn vẹn 3 lớp Guardrails (0-Token, sqlglot AST Allowlist động, EXPLAIN).
"""
import json
import re
from pathlib import Path
from typing import Any

from src.agents.graph import get_engine
from src.config import DATA_DIR

UPLOADS_DIR = DATA_DIR / "uploads"
REGISTRY_PATH = UPLOADS_DIR / "registry.json"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
ALLOWED_EXTENSIONS = {".csv", ".parquet"}

_NUMERIC_TYPES = ("INT", "BIGINT", "SMALLINT", "TINYINT", "DOUBLE", "FLOAT", "DECIMAL", "HUGEINT")


def _slugify_table_name(filename: str) -> str:
    stem = Path(filename).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    slug = slug[:36] or "dataset"
    return f"user_{slug}"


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
    """Đăng ký lại toàn bộ View Parquet đã upload vào DuckDB in-memory khi server khởi động."""
    reg = _load_registry()
    if not reg:
        return
    engine = get_engine()
    for table_name, meta in reg.items():
        p_path = Path(meta.get("parquet_path", ""))
        if p_path.exists():
            engine.register_parquet_view(table_name, p_path.as_posix())


def ingest_uploaded_file(filename: str, content: bytes) -> dict[str, Any]:
    """Validate, convert sang Parquet ZSTD, tạo DuckDB View và tự sinh Schema + KPI metadata."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Chỉ hỗ trợ định dạng .csv hoặc .parquet.")
    if not content:
        raise ValueError("File tải lên đang rỗng.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("Kích thước file vượt quá giới hạn 25 MB.")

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

        # Tạo View đọc-chỉ an toàn đa luồng trong DuckDB
        engine.register_parquet_view(table_name, parquet_path.as_posix())

        # Trích xuất Schema & Thống kê cơ bản
        desc_rows = cur.execute(f"DESCRIBE {table_name}").fetchall()
        columns = [{"name": r[0], "type": r[1]} for r in desc_rows]
        row_count = int(cur.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
    finally:
        cur.close()

    numeric_cols = [
        c["name"] for c in columns if any(t in c["type"].upper() for t in _NUMERIC_TYPES)
    ]
    dim_cols = [c["name"] for c in columns if c["name"] not in numeric_cols]

    # Tạo Schema Summary cho SQL Agent Prompt
    col_defs = ", ".join(f"{c['name']} {c['type']}" for c in columns)
    schema_summary = (
        f"BẢNG DỮ LIỆU NGƯỜI DÙNG VỪA TẢI LÊN (DUCKDB):\n"
        f"1. {table_name} ({col_defs})\n"
        f"Tổng số dòng: {row_count:,}. Chỉ dùng duy nhất bảng `{table_name}` và các cột liệt kê ở trên."
    )

    # Tự sinh 3 câu hỏi gợi ý thông minh theo đúng tên cột của file vừa upload
    samples = [
        {"label": f"Xem 10 dòng đầu ({table_name})", "query": f"Xem 10 dòng đầu tiên của bảng {table_name}"}
    ]
    if dim_cols and numeric_cols:
        samples.append(
            {
                "label": f"Top 10 {dim_cols[0]} theo {numeric_cols[0]}",
                "query": f"Top 10 {dim_cols[0]} có tổng {numeric_cols[0]} cao nhất trong bảng {table_name}",
            }
        )
    if numeric_cols:
        samples.append(
            {
                "label": f"Thống kê tổng & trung bình {numeric_cols[0]}",
                "query": f"Tính tổng, trung bình, lớn nhất và nhỏ nhất của cột {numeric_cols[0]} trong bảng {table_name}",
            }
        )
    elif dim_cols:
        samples.append(
            {
                "label": f"Đếm phân bố theo {dim_cols[0]}",
                "query": f"Thống kê số lượng dòng theo từng nhóm {dim_cols[0]} trong bảng {table_name}",
            }
        )

    meta = {
        "id": table_name,
        "name": f"{Path(filename).stem} (Uploaded)",
        "badge": ext.lstrip(".").upper(),
        "subtitle": f"{row_count:,} dòng • {len(columns)} cột • Parquet ZSTD",
        "parquet_path": str(parquet_path),
        "row_count": row_count,
        "columns": columns,
        "numeric_cols": numeric_cols,
        "dim_cols": dim_cols,
        "schema_summary": schema_summary,
        "sample_questions": samples[:3],
    }

    reg = _load_registry()
    reg[table_name] = meta
    _save_registry(reg)
    return meta
