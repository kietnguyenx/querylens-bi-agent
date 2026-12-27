# Dockerfile — QueryLens Production Image (Non-Root Hardened • Render / Cloud Run / HF Spaces Ready)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8020 \
    DUCKDB_MEMORY_LIMIT=256MB

WORKDIR /app

# 1. Cài dependencies trước để tận dụng Docker Layer Cache
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 2. Tạo user non-root uid=1000 (chuẩn bảo mật Kubernetes, Render, Cloud Run & HF Spaces)
RUN useradd -m -u 1000 appuser

# 3. Copy source code, cấu hình & Gold Marts nhẹ (~100 KB) cho Sample Sandbox
COPY --chown=1000:1000 configs/ ./configs/
COPY --chown=1000:1000 src/ ./src/
COPY --chown=1000:1000 data/parquet/gold/ ./data/parquet/gold/
COPY --chown=1000:1000 run.py ./

# 4. Tạo thư mục data có quyền ghi cho uid=1000 (phục vụ SQLite Checkpointer, QR Sync & Upload)
RUN mkdir -p /app/data/parquet/gold /app/data/parquet/detail /app/data/uploads \
    && chown -R 1000:1000 /app/data \
    && chmod -R 775 /app/data

USER 1000

EXPOSE 8020

# Kiểm tra sức khỏe container tự động qua /api/health (ưu tiên PORT của Render / Cloud Run)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; p=os.environ.get('PORT') or os.environ.get('APP_PORT','8020'); urllib.request.urlopen(f'http://127.0.0.1:{p}/api/health')" || exit 1

CMD ["sh", "-c", "uvicorn src.api.main:app --host 0.0.0.0 --port ${PORT:-${APP_PORT:-8020}}"]
