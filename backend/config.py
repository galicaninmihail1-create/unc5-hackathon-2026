"""Environment configuration; no secrets are exposed in HTTP responses."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    database_path: str = str(ROOT / "backend/database/unc5.sqlite3")
    cors_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    openrouter_api_key: str = field(default="", repr=False)
    openrouter_model: str = ""
    ai_timeout_seconds: float = 45

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(ROOT / ".env", override=False)
        return cls(
            database_path=os.getenv("DATABASE_PATH", str(ROOT / "backend/database/unc5.sqlite3")),
            cors_origins=tuple(
                origin.strip()
                for origin in os.getenv(
                    "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
                ).split(",")
                if origin.strip()
            ),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
            openrouter_model=os.getenv("OPENROUTER_MODEL", ""),
            ai_timeout_seconds=float(os.getenv("AI_TIMEOUT_SECONDS", "45")),
        )
