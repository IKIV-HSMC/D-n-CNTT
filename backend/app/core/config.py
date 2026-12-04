from pathlib import Path
from typing import List

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"
_BACKEND_ENV = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_ENV), str(_BACKEND_ENV), ".env"),
        extra="ignore",
    )

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://postgres:changeme@localhost:5432/docmind"

    # File upload
    MAX_UPLOAD_MB: int = 20
    STORAGE_PATH: str = "/storage/uploads"

    # Authentication
    AUTH_COOKIE_NAME: str = "docmind_session"
    AUTH_SESSION_TTL_DAYS: int = 7
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: str = "lax"
    GOOGLE_CLIENT_ID: str = ""
    NEXT_PUBLIC_GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLOCK_SKEW_SECONDS: int = 300

    # CORS – lưu dưới dạng JSON string trong .env, parse thành list
    CORS_ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://localhost:8080",
        "http://localhost:80",
        "http://localhost",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:8080",
        "http://127.0.0.1:80",
        "http://127.0.0.1",
    ]

    @model_validator(mode="after")
    def _normalize_auth_and_cors(self) -> "Settings":
        client_id = (self.GOOGLE_CLIENT_ID or self.NEXT_PUBLIC_GOOGLE_CLIENT_ID or "").strip().strip("\"'")
        self.GOOGLE_CLIENT_ID = client_id
        default_local_origins = [
            "http://localhost:3000",
            "http://localhost:8080",
            "http://localhost:80",
            "http://localhost",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:8080",
            "http://127.0.0.1:80",
            "http://127.0.0.1",
        ]
        merged = list(dict.fromkeys([*self.CORS_ORIGINS, *default_local_origins]))
        self.CORS_ORIGINS = merged

        ollama_host = (self.OLLAMA_HOST or "").strip().strip("\"'")
        if not ollama_host:
            ollama_host = "http://host.docker.internal:11434" if Path("/.dockerenv").exists() else "http://127.0.0.1:11434"
        elif not ollama_host.startswith(("http://", "https://")):
            ollama_host = f"http://{ollama_host}"
        if "://0.0.0.0" in ollama_host:
            replacement_host = "host.docker.internal" if Path("/.dockerenv").exists() else "127.0.0.1"
            ollama_host = ollama_host.replace("://0.0.0.0", f"://{replacement_host}", 1)
        self.OLLAMA_HOST = ollama_host
        return self

    # ── Ollama / AI model ─────────────────────────────────────────────────────
    # Host nơi Ollama đang chạy (mặc định local)
    OLLAMA_HOST: str = "http://localhost:11434"
    # Tên model đã import vào Ollama (xem hướng dẫn bên dưới)
    OLLAMA_MODEL: str = "mindmap-model"
    # Timeout (giây) cho mỗi lần gọi Ollama
    OLLAMA_TIMEOUT: float = 120.0

    # ── Hai bước AI ───────────────────────────────────────────────────────────
    # Provider nhận: ollama, gemini, openai. Mỗi bước cấu hình độc lập được.
    AI_STEP1_PROVIDER: str = "ollama"
    AI_STEP2_PROVIDER: str = "ollama"
    AI_STEP1_MODEL: str = ""
    AI_STEP2_MODEL: str = ""
    AI_TIMEOUT: float = 180.0
    GEMINI_API_KEY: str = ""
    OPENAI_API_KEY: str = ""

    @property
    def max_upload_bytes(self) -> int:
        return self.MAX_UPLOAD_MB * 1024 * 1024


settings = Settings()
