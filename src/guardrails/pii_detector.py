# src/guardrails/pii_detector.py
"""
Auto-PII Column Detector (Zero-Config Enterprise Governance).
Tự động phát hiện các cột chứa dữ liệu nhạy cảm / định danh cá nhân (PII) trên bất kỳ
bảng CSV, Excel, Parquet hay PostgreSQL/MySQL nào vừa kết nối để AST Validator chặn ngay lập tức.
"""
import re

# Regex đa ngôn ngữ (Tiếng Việt + Tiếng Anh) phủ các nhóm PII phổ biến trong doanh nghiệp
_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(^|_)(email|e_mail|mail_addr)(_|$)"), "email"),
    (re.compile(r"(?i)(^|_)(phone|mobile|tel|telephone|sdt|so_dien_thoai|hotline)(_|$)"), "phone"),
    (re.compile(r"(?i)(^|_)(cccd|cmnd|ssn|national_id|passport|id_card|citizen_id|tax_id|mst)(_|$)"), "government_id"),
    (re.compile(r"(?i)(^|_)(password|passwd|pwd|secret|api_key|access_token|private_key|salt|hash)(_|$)"), "credential"),
    (re.compile(r"(?i)(^|_)(credit_card|card_number|cvv|iban|bank_account|so_tai_khoan|stk)(_|$)"), "financial_pii"),
    (re.compile(r"(?i)(^|_)(salary|luong|base_pay|bonus_secret|payroll)(_|$)"), "hr_sensitive"),
    (re.compile(r"(?i)(^|_)(customer_unique_id|home_address|dia_chi_nha|street_address)(_|$)"), "personal_identifier"),
]


def detect_pii_columns(column_names: list[str]) -> dict[str, str]:
    """Trả về mapping {column_name_lower: pii_category} cho mọi cột bị phát hiện nhạy cảm."""
    detected: dict[str, str] = {}
    for col in column_names:
        clean = (col or "").strip()
        if not clean:
            continue
        for pat, category in _PII_PATTERNS:
            if pat.search(clean):
                detected[clean.lower()] = category
                break
    return detected
