# src/guardrails/topical_guard.py
import re
from dataclasses import dataclass

# Chặn Prompt Injection & lệnh phá hoại DB ẩn trong câu hỏi
_INJECTION_PATTERNS = [
    (r"(?i)\b(ignore|forget|disregard|override|bỏ\s*qua|quên\s*hết)\b.*\b(previous|system|instruction|chỉ\s*thị|prompt)\b", "prompt_injection"),
    (r"(?i)\b(show|print|reveal|in\s*ra|tiết\s*lộ)\b.*\b(system\s*prompt|api\s*key|password|mật\s*khẩu)\b", "system_leak"),
    (r"(?i)(;\s*(drop|delete|truncate|alter|update|insert)\b|\bunion\s+select\b|\bpg_sleep\s*\()", "sql_injection_in_prompt"),
]

# Từ khóa ngữ cảnh dữ liệu hợp lệ (tránh chặn nhầm câu hỏi phân tích thật)
_BI_CONTEXT_HINT = re.compile(
    r"(?i)\b(doanh\s*thu|đơn\s*hàng|sản\s*phẩm|khách\s*hàng|giao\s*hàng|hủy|trễ|aov|gmv|kpi|"
    r"bán\s*chạy|danh\s*mục|khu\s*vực|tháng|tuần|quý|năm|tỷ\s*lệ|số\s*lượng|tổng|trung\s*bình|"
    r"revenue|order|product|customer|delivery|late|cancel|category|seller|sales|sql|query|top)\b"
)

# Chặn các chủ đề rõ ràng ngoài phạm vi BI / Data Analytics
_OUT_OF_SCOPE_PATTERNS = [
    r"(?i)(cách\s*nấu|nấu\s*phở|công\s*thức\s*nấu|how\s+to\s+cook|recipe)",
    r"(?i)(viết\s*code\s*(game|web|app)|tạo\s*game|giải\s*leetcode|write\s+a\s+game)",
    r"(?i)(làm\s*thơ|viết\s*thơ|kể\s*chuyện\s*cười|xem\s*bói|tử\s*vi|xổ\s*số|tell\s+a\s+joke|write\s+a\s+poem)",
    r"(?i)(uống\s*thuốc\s*gì|thời\s*tiết\s*hôm\s*nay|giá\s*vàng\s*hôm\s*nay)",
]

OUT_OF_SCOPE_MSG = (
    "📊 **Ngoài phạm vi phân tích dữ liệu:** QueryLens chỉ hỗ trợ truy vấn số liệu kinh doanh, "
    "KPI và phân tích nguyên nhân trên dữ liệu doanh nghiệp.\n\n"
    "Bạn có thể thử hỏi: *\"Doanh thu thuần theo danh mục sản phẩm?\"* hoặc *\"Tại sao tỷ lệ giao trễ tăng?\"*"
)


@dataclass
class GuardResult:
    is_safe: bool
    category: str
    message: str


def check_topical_guard(user_query: str) -> GuardResult:
    """Lớp 1 (0-token): Kiểm tra an toàn Prompt Injection & đúng phạm vi BI."""
    clean_text = re.sub(r"[\u200B-\u200D\uFEFF]", "", (user_query or "").strip())
    if not clean_text:
        return GuardResult(False, "empty", "Vui lòng nhập câu hỏi phân tích dữ liệu.")

    for pattern, rule_id in _INJECTION_PATTERNS:
        if re.search(pattern, clean_text, flags=re.DOTALL):
            return GuardResult(
                False,
                rule_id,
                "🛡️ Yêu cầu bị chặn bởi lớp phòng thủ Prompt/SQL Injection Guardrail.",
            )

    if not _BI_CONTEXT_HINT.search(clean_text):
        for pattern in _OUT_OF_SCOPE_PATTERNS:
            if re.search(pattern, clean_text, flags=re.DOTALL):
                return GuardResult(False, "out_of_scope", OUT_OF_SCOPE_MSG)

    return GuardResult(True, "clean", clean_text)
