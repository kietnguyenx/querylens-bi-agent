# run.py — Khởi chạy QueryLens theo APP_HOST & APP_PORT trong file .env / src/config.py
import uvicorn
from src.config import get_settings


def main():
    settings = get_settings()
    uvicorn.run(
        "src.api.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=True,
    )


if __name__ == "__main__":
    main()
