"""Environment configuration; no secrets are exposed in HTTP responses."""

import logging
import math
import os
from dataclasses import dataclass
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


def _integer(name: str, default: int, lower: int, upper: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
        if lower <= value <= upper:
            return value
    except ValueError:
        pass
    logger.warning("Invalid %s, using %s", name, default)
    return default


def discussion_ttl_seconds() -> int:
    """R-03 deadline for new ballots. Existing deadlines remain immutable."""
    return _integer("HAKAI_DISCUSSION_TTL_SECONDS", 24 * 60 * 60, 1, 2**31 - 1)


def _optional_budget(name: str) -> int | None:
    value = os.getenv(name, "").strip()
    if not value:
        return None
    try:
        limit = int(value)
    except ValueError:
        limit = -1
    if not 0 <= limit <= 100000:
        raise ValueError(f"{name} must be empty or an integer between 0 and 100000")
    return limit


@dataclass(frozen=True)
class Settings:
    database_path: str = str(ROOT / "backend/database/unc5.sqlite3")
    cors_origins: tuple[str, ...] = LOCAL_ORIGINS
    secure_session_cookie: bool = True
    ai_timeout_seconds: float = 45
    gigachat_free_quota_confirmed: bool = False
    ai_disabled: bool = False
    hako_enabled: bool = False
    hako_model: str = "GigaChat-2"
    hako_daily_requests: int = 20
    hako_project_daily_requests: int | None = None
    hako_actor_daily_requests: int | None = None
    hako_queue_limit: int = 50
    hako_concurrency: int = 1
    hako_max_attempts: int = 3
    hako_review_interval_seconds: int = 300
    hako_defense_audit_lead_seconds: int = 3600
    hako_defense_critical_seconds: int = 900
    hako_risk_review_minutes: tuple[int, ...] = (60, 180, 360, 1440, 30)

    def case_ai_available(self) -> bool:
        return self.hako_enabled and not self.ai_disabled and self.gigachat_free_quota_confirmed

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
            ai_timeout_seconds=timeout,
            ai_disabled=os.getenv("AI_DISABLED", "false").strip().lower() == "true",
            hako_enabled=os.getenv("HAKO_ENABLED", "false").strip().lower() == "true",
            hako_model=(os.getenv("GIGACHAT_MODEL") or cls.hako_model).strip() or cls.hako_model,
            hako_daily_requests=_integer("HAKO_DAILY_REQUESTS", 20, 0, 100000),
            hako_project_daily_requests=_optional_budget("HAKO_PROJECT_DAILY_REQUESTS"),
            hako_actor_daily_requests=_optional_budget("HAKO_ACTOR_DAILY_REQUESTS"),
            hako_queue_limit=_integer("HAKO_QUEUE_LIMIT", 50, 1, 1000),
            hako_concurrency=_integer("HAKO_CONCURRENCY", 1, 1, 8),
            hako_max_attempts=_integer("HAKO_MAX_ATTEMPTS", 3, 1, 3),
            hako_review_interval_seconds=_integer("HAKO_REVIEW_INTERVAL_SECONDS", 300, 30, 3600),
            hako_defense_audit_lead_seconds=_integer(
                "HAKO_DEFENSE_AUDIT_LEAD_SECONDS", 3600, 60, 86400
            ),
            hako_defense_critical_seconds=_integer("HAKO_DEFENSE_CRITICAL_SECONDS", 900, 60, 86400),
            hako_risk_review_minutes=tuple(
                _integer(f"HAKO_REVIEW_{key}_MINUTES", value, 1, 10080)
                for key, value in zip(
                    ("SHORT", "MEDIUM", "WEEK", "LONG", "FINAL"),
                    cls.hako_risk_review_minutes,
                    strict=True,
                )
            ),
            gigachat_free_quota_confirmed=(
                os.getenv("GIGACHAT_FREE_QUOTA_CONFIRMED", "false").strip().lower() == "true"
            ),
        )
