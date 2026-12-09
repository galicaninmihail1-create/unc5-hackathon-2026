"""Environment configuration; no secrets are exposed in HTTP responses."""

import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

LOCAL_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
)

ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Settings:
    database_path: str = str(ROOT / "backend/database/unc5.sqlite3")
    cors_origins: tuple[str, ...] = LOCAL_ORIGINS
    secure_session_cookie: bool = True
    openrouter_api_key: str = field(default="", repr=False)
    openrouter_model: str = ""
    ai_timeout_seconds: float = 45
    gigachat_free_quota_confirmed: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(ROOT / ".env", override=False)
        timeout = cls.ai_timeout_seconds
        raw_timeout = os.getenv("AI_TIMEOUT_SECONDS", "").strip()
        if raw_timeout:
            try:
                timeout = float(raw_timeout)
                if not math.isfinite(timeout) or timeout <= 0:
                    raise ValueError
            except ValueError:
                timeout = cls.ai_timeout_seconds
                logger.warning("Invalid AI_TIMEOUT_SECONDS, using %s seconds", timeout)
        return cls(
            database_path=os.getenv("DATABASE_PATH") or cls.database_path,
            cors_origins=tuple(
                origin.strip()
                for origin in os.getenv("CORS_ORIGINS", ",".join(LOCAL_ORIGINS)).split(",")
                if origin.strip()
            ),
            secure_session_cookie=(
                os.getenv("AUTH_SECURE_COOKIE", "true").strip().lower() != "false"
            ),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
            openrouter_model=os.getenv("OPENROUTER_MODEL", "").strip(),
            ai_timeout_seconds=timeout,
            gigachat_free_quota_confirmed=(
                os.getenv("GIGACHAT_FREE_QUOTA_CONFIRMED", "false").strip().lower() == "true"
            ),
        )
