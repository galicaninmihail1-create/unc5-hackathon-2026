"""Strict structured-JSON normalization shared by Hako validators (AUD-010).

Transport (GigaChatClient) returns raw text; structured validation performs
whole-document BOM/whitespace and single full-fence stripping only. Arbitrary
prose around fences, partial fences, duplicate keys and NaN/Infinity are rejected.
"""

from __future__ import annotations

import json
import re
from typing import Any

_FULL_FENCE_RE = re.compile(
    r"\A```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\Z",
    re.IGNORECASE | re.DOTALL,
)
_INLINE_FENCE_RE = re.compile(
    r"\A```(?:json)?\s+([\{\[].*[\}\]])\s*```\Z",
    re.IGNORECASE | re.DOTALL,
)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def normalize_structured_json(raw_text: str) -> str:
    """Strip UTF-8 BOM, outer whitespace, and a single full markdown code fence."""
    cleaned = raw_text.lstrip("\ufeff").strip()
    match = _FULL_FENCE_RE.fullmatch(cleaned) or _INLINE_FENCE_RE.fullmatch(cleaned)
    if match:
        return match.group(1).strip()
    return cleaned


def decode_structured_json(raw_text: str) -> Any:
    """Normalize and strictly decode a single JSON payload without NaN or duplicate keys."""
    cleaned = normalize_structured_json(raw_text)
    if not cleaned:
        raise ValueError("empty json")
    value = json.loads(cleaned, object_pairs_hook=_unique_pairs)
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return value
