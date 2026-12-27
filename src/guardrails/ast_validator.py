# src/guardrails/ast_validator.py
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from src.config import load_schema_policy


@dataclass
class ASTValidationResult:
    is_valid: bool
    safe_sql: str
    reason: str
    referenced_tables: list[str]


def validate_sql_ast(sql: str) -> ASTValidationResult:
    """Phân tích cây cú pháp SQL (AST) và áp dụng chính sách bảo mật từ schema_policy.yaml."""
    policy = load_schema_policy()
    sec = policy["security"]
    dialect = policy.get("dialect", "duckdb")

    allowed_tables = {t.lower() for t in sec["allowed_tables"]}
    forbidden_cols = {c.lower() for c in sec.get("forbidden_columns", [])}
    try:
        from src.api.services.upload_service import get_uploaded_datasets, get_uploaded_table_names

        allowed_tables |= {t.lower() for t in get_uploaded_table_names()}
        for meta in get_uploaded_datasets().values():
            forbidden_cols |= {c.lower() for c in (meta.get("pii_columns") or {}).keys()}
    except Exception:
        pass
    try:
        from src.connectors.manager import get_dynamic_allowed_tables, get_dynamic_pii_columns

        allowed_tables |= get_dynamic_allowed_tables()
        forbidden_cols |= get_dynamic_pii_columns()
    except Exception:
        pass
    forbidden_funcs = {f.lower() for f in sec.get("forbidden_functions", [])}
    default_limit = int(sec.get("default_limit", 100))
    max_limit = int(sec.get("max_limit", 1000))

    raw_sql = (sql or "").strip()
    if not raw_sql:
        return ASTValidationResult(False, "", "Câu SQL rỗng.", [])

    try:
        parsed = sqlglot.parse(raw_sql, read=dialect)
    except Exception as e:
        return ASTValidationResult(False, "", f"Lỗi cú pháp SQL: {e}", [])

    # 1. Chặn Stacked Queries & bắt buộc toàn bộ câu truy vấn là SELECT (hỗ trợ cả UNION / CTE SELECT)
    if len(parsed) != 1 or not isinstance(parsed[0], (exp.Select, exp.Union)):
        return ASTValidationResult(
            False, "", "🛡️ Chỉ cho phép duy nhất 1 câu lệnh SELECT (cấm DDL/DML).", []
        )

    tree = parsed[0]
    if isinstance(tree, exp.Union):
        for sub in (tree.left, tree.right):
            if not isinstance(sub, (exp.Select, exp.Union, exp.Subquery)):
                return ASTValidationResult(
                    False, "", "🛡️ Mọi nhánh trong UNION bắt buộc phải là SELECT hợp lệ.", []
                )

    # 2. Kiểm tra hàm cấm TRƯỚC bảng allowlist (tránh báo 'Bảng "" không nằm trong allowlist' khi gọi read_parquet/duckdb_tables)
    for node in tree.find_all((exp.Anonymous, exp.Func)):
        fname = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
        if fname in forbidden_funcs or fname.startswith("duckdb_"):
            return ASTValidationResult(
                False, "", f"🛡️ Hàm '{fname}' bị cấm thực thi.", []
            )

    # 3. Thu thập tên CTE (nếu có WITH ... AS) để không nhầm với tên bảng thật
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}

    # 4. Kiểm tra bảng (Allowlist)
    ref_tables: list[str] = []
    for tbl in tree.find_all(exp.Table):
        t_name = tbl.name.lower()
        if t_name in cte_names:
            continue
        if t_name not in allowed_tables:
            disp = tbl.name or tbl.sql(dialect=dialect)
            return ASTValidationResult(
                False, "", f"🛡️ Bảng '{disp}' không nằm trong danh sách cho phép.", []
            )
        if t_name not in ref_tables:
            ref_tables.append(t_name)

    # 5. Kiểm tra cột nhạy cảm
    for col in tree.find_all(exp.Column):
        if col.name.lower() in forbidden_cols:
            return ASTValidationResult(
                False, "", f"🛡️ Cột '{col.name}' bị hạn chế truy cập vì chứa định danh nhạy cảm.", ref_tables
            )

    # 6. Tự động ép LIMIT an toàn
    limit_node = tree.args.get("limit")
    if limit_node is None:
        tree = tree.limit(default_limit)
    else:
        try:
            val = int(limit_node.expression.name)
            if val > max_limit:
                tree = tree.limit(max_limit)
        except Exception:
            tree = tree.limit(default_limit)

    return ASTValidationResult(True, tree.sql(dialect=dialect), "OK", ref_tables)
