"""Shared bounds on material already selected for an existing Hako operation."""

import re
from collections.abc import Iterable

from backend.services.errors import DomainError

CREDENTIAL_MARKER = re.compile(
    r"(?i)(?:api[_ -]?key|token|password|passwd|secret|credentials|authorization|пароль|токен)"
    r"\s*[:=]|bearer\s+|-----BEGIN [^-\n]*PRIVATE KEY-----"
    r"|https?://[^\s/@:]+:[^\s/@]+@"
)
CONFIDENTIAL_MARKER = re.compile(
    r"(?im)^\s*(?:confidential|конфиденциально)\s*[:\n]|\[confidential\]"
)


def select_fields(record: dict, fields: Iterable[str]) -> dict:
    return {key: record[key] for key in fields if key in record}


def restricted_text(value: str) -> bool:
    return bool(CREDENTIAL_MARKER.search(value) or CONFIDENTIAL_MARKER.search(value))


def check_material(value: object) -> None:
    if isinstance(value, str) and restricted_text(value):
        raise DomainError("ai_context_restricted", "Материалы требуют ручной проверки.", 422)
    if isinstance(value, dict):
        for item in value.values():
            check_material(item)
    elif isinstance(value, list):
        for item in value:
            check_material(item)
