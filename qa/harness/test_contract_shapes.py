"""WP3: проверки формы контракта и синтетических fixtures.

Проверяется только структура и безопасность тестовых данных: соответствие
operations.json, отсутствие квот/usage/секретов, безопасные коды ошибок.
Это НЕ продуктовый тест: успешный прогон означает FIXTURE, а не PASS.

Запуск:
    .venv/bin/python -m pytest qa/harness -q
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = ROOT / "qa/fixtures/contract"
SYNTHETIC_DIR = ROOT / "qa/fixtures/synthetic"

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
CASE_ID = re.compile(r"^Q\d{2}$")
SYNTHETIC_ID = re.compile(r"^[A-Z][A-Z0-9_]+$")
SECRET_PATTERNS = (
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{20,}"),
    re.compile(r"(?i)password\s*[:=]\s*\S+"),
)
KINDS = {"ok", "error"}
ALLOWED_ERROR_CODES = {
    "action_required",
    "ai_unavailable",
    "authentication_required",
    "conflict",
    "consent_required",
    "csrf_rejected",
    "forbidden",
    "hold_active",
    "insufficient_evidence",
    "internal_error",
    "invalid_state",
    "not_found",
    "rate_limited",
    "secret_blocked",
    "unavailable",
    "validation_error",
    "version_conflict",
}
FORBIDDEN_KEYS = {
    "budget",
    "cost",
    "costs",
    "limits",
    "price",
    "provider",
    "quota",
    "quotas",
    "raw",
    "remaining",
    "stack",
    "tokens",
    "traceback",
    "usage",
}


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def iter_keys(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from iter_keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_keys(child)


def required_inputs(
    op: str, operations: dict
) -> tuple[list[str], list[list[str]], dict[str, list[str]]]:
    """Возвращает обязательные поля, группы альтернатив и допустимые значения."""
    required: list[str] = []
    alternatives: list[list[str]] = []
    value_sets: dict[str, list[str]] = {}
    for raw in operations[op]["input"]:
        name = raw.strip()
        optional = name.endswith("?")
        name = name.rstrip("?").strip()
        if "=" in name:
            key, _, values = name.partition("=")
            key = key.strip()
            required.append(key)
            if "|" in values:
                value_sets[key] = [part.strip() for part in values.split("|")]
        elif "|" in name:
            alternatives.append([part.strip() for part in name.split("|")])
        elif not optional:
            required.append(name)
    return required, alternatives, value_sets


OPERATIONS = {
    item["op"]: item for item in load(CONTRACT_DIR / "operations.json")["operations"]
}
SCENARIOS = load(CONTRACT_DIR / "scenarios.json")["cases"]
PROVIDER_VECTORS = load(CONTRACT_DIR / "provider_vectors.json")["vectors"]
BASELINE = load(CONTRACT_DIR / "baseline_fixtures.json")

SYNTHETIC_FILES = sorted(SYNTHETIC_DIR.glob("*.json"))
SYNTHETIC_PAYLOADS = {path.name: load(path) for path in SYNTHETIC_FILES}
SYNTHETIC_CASES = [
    (path.stem, case)
    for path in SYNTHETIC_FILES
    for case in SYNTHETIC_PAYLOADS[path.name]["cases"]
]


def test_synthetic_files_are_marked_demo_only() -> None:
    assert SYNTHETIC_FILES, "нет синтетических fixtures"
    for path, payload in SYNTHETIC_PAYLOADS.items():
        assert payload["synthetic"] is True, path
        assert payload["demo_only"] is True, path
        assert payload["cases"], path
        assert payload.get("source"), path


def test_synthetic_case_ids_are_unique() -> None:
    ids = [case["id"] for _, case in SYNTHETIC_CASES]
    assert len(ids) == len(set(ids)), "дублирование ID fixtures"


@pytest.mark.parametrize(("area", "case"), SYNTHETIC_CASES,
                         ids=[f"{area}-{case['id']}" for area, case in SYNTHETIC_CASES])
def test_case_shape(area: str, case: dict) -> None:
    assert SYNTHETIC_ID.match(case["id"]), case["id"]
    assert case["op"] in OPERATIONS, case["op"]
    assert case["covers"], case["id"]
    assert set(case["covers"]) <= {f"Q{number:02d}" for number in range(1, 31)}
    assert isinstance(case["input"], dict), case["id"]
    assert isinstance(case["response"], dict), case["id"]
    assert case["response"]["kind"] in KINDS, case["id"]
    assert len(case["expect"]) >= 10, case["id"]


@pytest.mark.parametrize(("area", "case"), SYNTHETIC_CASES,
                         ids=[f"{area}-{case['id']}" for area, case in SYNTHETIC_CASES])
def test_inputs_match_logical_contract(area: str, case: dict) -> None:
    required, alternatives, value_sets = required_inputs(case["op"], OPERATIONS)
    for name in required:
        assert name in case["input"], f"{case['id']}: нет поля {name}"
    for group in alternatives:
        assert any(name in case["input"] for name in group), (
            f"{case['id']}: нужно одно из {group}"
        )
    for key, values in value_sets.items():
        assert case["input"].get(key) in values, f"{case['id']}: {key} вне {values}"
    assert "actor_id" not in case["input"], "actor берётся из сессии, не из клиента"
    assert not (set(iter_keys(case["input"])) & FORBIDDEN_KEYS), case["id"]


@pytest.mark.parametrize(("area", "case"), SYNTHETIC_CASES,
                         ids=[f"{area}-{case['id']}" for area, case in SYNTHETIC_CASES])
def test_response_is_safe_and_shaped(area: str, case: dict) -> None:
    response = case["response"]
    keys = set(iter_keys(response))
    assert not (keys & FORBIDDEN_KEYS), f"{case['id']}: запрещённые поля {keys & FORBIDDEN_KEYS}"
    assert isinstance(response["data"], dict), case["id"]
    if response["kind"] == "error":
        error = response["data"]
        assert set(error) == {"code", "message"}, case["id"]
        assert error["code"] in ALLOWED_ERROR_CODES, f"{case['id']}: {error['code']}"
        assert 0 < len(error["message"]) <= 300, case["id"]
        lowered = error["message"].lower()
        for marker in ("gigachat", "http://", "https://", "traceback", "stack"):
            assert marker not in lowered, f"{case['id']}: утечка {marker}"


@pytest.mark.parametrize(("area", "case"), SYNTHETIC_CASES,
                         ids=[f"{area}-{case['id']}" for area, case in SYNTHETIC_CASES])
def test_versions_and_timestamps(area: str, case: dict) -> None:
    for key, value in case["input"].items():
        if key == "expected_version":
            assert isinstance(value, int) and value >= 0, case["id"]
        if key.endswith("_at") or key.endswith("_from"):
            assert TIMESTAMP.match(value), f"{case['id']}: {key}={value}"
    for key, value in case["response"]["data"].items():
        if key == "version":
            assert isinstance(value, int) and value >= 0, case["id"]
        if key.endswith("_at") or key.endswith("_from"):
            assert TIMESTAMP.match(value), f"{case['id']}: {key}={value}"


def test_every_logical_operation_is_exercised() -> None:
    covered = {case["op"] for _, case in SYNTHETIC_CASES}
    missing = sorted(set(OPERATIONS) - covered)
    assert not missing, f"operations без fixtures: {missing}"


def test_contract_scenarios_reference_known_operations() -> None:
    ids = [case["id"] for case in SCENARIOS]
    assert len(ids) == len(set(ids))
    for case in SCENARIOS:
        assert case["op"] in OPERATIONS, case["id"]
        assert case["response"]["kind"] in KINDS, case["id"]
        assert len(case["expect"]) >= 10, case["id"]
        assert not (set(iter_keys(case["response"])) & FORBIDDEN_KEYS), case["id"]


def test_baseline_fixture_routes_are_synthetic_http() -> None:
    assert BASELINE["synthetic"] is True
    routes = BASELINE["routes"]
    assert len(routes) >= 18
    for route in routes:
        assert route["method"] in {"GET", "POST", "PUT", "PATCH", "DELETE"}
        assert route["path"].startswith("/api/v1/"), route["path"]
        assert isinstance(route["status"], int) and 100 <= route["status"] <= 599
        assert isinstance(route["body"], dict | list)


def test_provider_vectors_cover_the_seam() -> None:
    ids = [vector["id"] for vector in PROVIDER_VECTORS]
    assert ids == [f"P{number:02d}" for number in range(1, len(ids) + 1)]
    for vector in PROVIDER_VECTORS:
        assert vector["input"], vector["id"]
        expected = vector["expected"].lower()
        assert expected, vector["id"]
        assert "usage=0" not in expected and "zero usage" not in expected, vector["id"]
        assert not (set(iter_keys({"expected": vector["expected"]})) & FORBIDDEN_KEYS)


def test_no_secret_patterns_in_fixtures() -> None:
    paths = list(SYNTHETIC_DIR.glob("*.json")) + list(CONTRACT_DIR.glob("*.json"))
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for pattern in SECRET_PATTERNS:
            assert not pattern.search(text), f"{path.name}: {pattern.pattern}"
