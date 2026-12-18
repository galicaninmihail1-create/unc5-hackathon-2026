"""Independent unit tests for CI hygiene and OpenAPI contract checkers.

Can be executed without importing backend/ (for example, on Windows prior to AUD-006):
    python -m pytest --noconftest -q tests/test_prep_checkers.py
"""

from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from check_openapi import (  # noqa: E402
    compare_openapi_compatibility,
    inspect_openapi_specs,
    resolve_baseline_path,
    validate_openapi_structure,
)
from check_repo_hygiene import find_forbidden_paths  # noqa: E402


def _csrf_param() -> dict:
    return {
        "name": "X-Hakai-CSRF",
        "in": "header",
        "required": True,
        "schema": {"const": "1", "type": "string"},
    }


def _sample_spec() -> dict:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Test", "version": "1.0.0"},
        "paths": {
            "/api/v1/items": {
                "get": {
                    "operationId": "list_items",
                    "parameters": [
                        {
                            "name": "limit",
                            "in": "query",
                            "required": False,
                            "schema": {"type": "integer"},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ItemList"}
                                }
                            },
                        }
                    },
                },
                "post": {
                    "operationId": "create_item",
                    "parameters": [_csrf_param()],
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/ItemCreate"}
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "Created",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Item"}
                                }
                            },
                        }
                    },
                },
            }
        },
        "components": {
            "schemas": {
                "ItemCreate": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {
                        "name": {"type": "string"},
                        "kind": {"type": "string", "enum": ["a", "b"]},
                    },
                },
                "Item": {
                    "type": "object",
                    "required": ["id", "name"],
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    },
                },
                "ItemList": {
                    "type": "object",
                    "required": ["items"],
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Item"},
                        }
                    },
                },
            }
        },
    }


def test_repo_hygiene_detects_env_db_wal_shm_keys_and_allows_example() -> None:
    tracked = [
        ".env",
        ".env.local",
        ".env.production",
        ".env.example",
        "backend/database/unc5.sqlite3",
        "backend/database/unc5.sqlite3-wal",
        "backend/database/unc5.sqlite3-shm",
        "tmp/cache.db-journal",
        "certs/private.key",
        "certs/server.pem",
        "docs/.DS_Store",
        "backend/main.py",
    ]
    violations = find_forbidden_paths(tracked)
    assert violations == [
        ".env",
        ".env.local",
        ".env.production",
        "backend/database/unc5.sqlite3",
        "backend/database/unc5.sqlite3-shm",
        "backend/database/unc5.sqlite3-wal",
        "certs/private.key",
        "certs/server.pem",
        "docs/.DS_Store",
        "tmp/cache.db-journal",
    ]
    assert ".env.example" not in violations
    assert "backend/main.py" not in violations


def test_openapi_structure_valid_and_catches_csrf_refs_duplicates() -> None:
    spec = _sample_spec()
    summary, errors = validate_openapi_structure(spec)
    assert errors == []
    assert summary["operations"] == 2
    assert summary["csrf_writes"] == 1

    broken = copy.deepcopy(spec)
    broken["paths"]["/api/v1/items"]["post"]["parameters"] = []
    broken["paths"]["/api/v1/items"]["post"]["operationId"] = "list_items"
    broken["paths"]["/api/v1/items"]["get"]["responses"]["200"]["content"]["application/json"][
        "schema"
    ] = {"$ref": "#/components/schemas/MissingModel"}
    _, bad_errors = validate_openapi_structure(broken)
    joined = "\n".join(bad_errors)
    assert "X-Hakai-CSRF" in joined
    assert "Duplicate operationId" in joined
    assert "Unresolved $ref" in joined


def test_openapi_compatibility_allows_additive_changes() -> None:
    base = _sample_spec()
    curr = copy.deepcopy(base)
    curr["paths"]["/api/v1/items"]["get"]["parameters"].append(
        {"name": "offset", "in": "query", "required": False, "schema": {"type": "integer"}}
    )
    curr["components"]["schemas"]["ItemCreate"]["properties"]["tag"] = {"type": "string"}
    curr["components"]["schemas"]["ItemCreate"]["properties"]["kind"]["enum"].append("c")
    curr["components"]["schemas"]["Item"]["properties"]["created_at"] = {"type": "string"}
    curr["paths"]["/api/v1/health"] = {
        "get": {"operationId": "health", "responses": {"200": {"description": "OK"}}}
    }
    summary, errors = inspect_openapi_specs(curr, base)
    assert errors == []
    assert summary["baseline"]["added"] == ["GET /api/v1/health"]
    assert summary["baseline"]["removed"] == []


def test_openapi_compatibility_detects_breaking_param_request_and_response_changes() -> None:
    base = _sample_spec()

    # 1. Parameter becomes required + new required parameter added
    curr = copy.deepcopy(base)
    curr["paths"]["/api/v1/items"]["get"]["parameters"][0]["required"] = True
    curr["paths"]["/api/v1/items"]["get"]["parameters"].append(
        {"name": "project_id", "in": "query", "required": True, "schema": {"type": "string"}}
    )
    _, errs = compare_openapi_compatibility(base, curr)
    assert any("limit became required" in e for e in errs)
    assert any("added required parameter query:project_id" in e for e in errs)

    # 2. Request schema: added required field & removed enum value
    curr = copy.deepcopy(base)
    curr["components"]["schemas"]["ItemCreate"]["required"].append("kind")
    curr["components"]["schemas"]["ItemCreate"]["properties"]["kind"]["enum"] = ["a"]
    _, errs = compare_openapi_compatibility(base, curr)
    assert any("added required request field 'kind'" in e for e in errs)
    assert any("request enum values removed" in e for e in errs)

    # 3. Response schema: removed property, required->optional, type widened to null
    curr = copy.deepcopy(base)
    del curr["components"]["schemas"]["Item"]["properties"]["note"]
    curr["components"]["schemas"]["Item"]["required"] = ["id"]
    curr["components"]["schemas"]["Item"]["properties"]["id"] = {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    _, errs = compare_openapi_compatibility(base, curr)
    assert any("removed response property 'note'" in e for e in errs)
    assert any("required response field 'name' became optional" in e for e in errs)
    assert any("response type widened/changed" in e for e in errs)

    # 4. Removed operation and removed 201 response
    curr = copy.deepcopy(base)
    del curr["paths"]["/api/v1/items"]["post"]
    _, errs = compare_openapi_compatibility(base, curr)
    assert any("removed operations" in e for e in errs)


def test_openapi_compatibility_handles_recursive_schemas() -> None:
    base = _sample_spec()
    base["components"]["schemas"]["Node"] = {
        "type": "object",
        "required": ["id"],
        "properties": {
            "id": {"type": "string"},
            "child": {"$ref": "#/components/schemas/Node"},
        },
    }
    base["paths"]["/api/v1/items"]["get"]["responses"]["200"]["content"]["application/json"][
        "schema"
    ] = {"$ref": "#/components/schemas/Node"}
    _, errs = compare_openapi_compatibility(base, copy.deepcopy(base))
    assert errs == []


def test_resolve_baseline_prefers_be008_final_when_present(tmp_path: Path) -> None:
    (tmp_path / "OPENAPI_BE-006B_FINAL.json").write_text("{}", encoding="utf-8")
    (tmp_path / "OPENAPI_BE-007_FINAL.json").write_text("{}", encoding="utf-8")
    assert resolve_baseline_path(tmp_path) == tmp_path / "OPENAPI_BE-007_FINAL.json"

    (tmp_path / "OPENAPI_BE-008_FINAL.json").write_text("{}", encoding="utf-8")
    assert resolve_baseline_path(tmp_path) == tmp_path / "OPENAPI_BE-008_FINAL.json"


from load_benchmark import (  # noqa: E402
    LatencyCollector,
    compute_storage_bytes,
    evaluate_scenario_verdict,
    prepare_isolated_run_dir,
    sanitize_offline_env,
)


def _passing_load_result() -> dict:
    return {
        "requested_journal_mode": "wal",
        "expected_worker_jobs": 3,
        "fake_worker_calls": 3,
        "fake_worker_errors": [],
        "execution_errors": [],
        "visibility_under_load": {"samples": 4, "delivered": 4, "missed": 0, "over_5s": 0},
        "visibility_at_rest": {"samples": 5, "delivered": 5, "missed": 0, "over_5s": 0},
        "metrics": {
            "total_5xx": 0,
            "transport_errors": {},
            "unexpected_4xx": {},
            "expected_conflicts": {"add_blocker:409:version_conflict": 1},
            "operations": {
                "snapshot_baseline": {"success_count": 1},
                "poll_empty_baseline": {"success_count": 1},
                "put_work_focus": {"success_count": 10},
                "add_blocker": {"success_count": 10},
                "resolve_blocker": {"success_count": 10},
                "poll_events": {"success_count": 20},
            },
        },
        "integrity": {
            "ok": True,
            "journal_mode": "wal",
            "ai_job_states": {"succeeded": 3},
            "table_counts": {"ai_proposals": 3},
        },
    }


def test_load_verdict_rejects_false_passes() -> None:
    ok_res = _passing_load_result()
    assert evaluate_scenario_verdict(ok_res) == {"ok": True, "reasons": []}

    # Unexpected 4xx, transport error, zero worker work, journal mismatch, missed visibility
    bad = copy.deepcopy(ok_res)
    bad["metrics"]["unexpected_4xx"] = {"add_blocker:403:forbidden": 1}
    bad["metrics"]["transport_errors"] = {"poll_events:ReadTimeout": 1}
    bad["fake_worker_calls"] = 0
    bad["integrity"]["journal_mode"] = "delete"
    bad["visibility_under_load"]["over_5s"] = 1
    verdict = evaluate_scenario_verdict(bad)
    assert verdict["ok"] is False
    joined = "\n".join(verdict["reasons"])
    assert "unexpected_4xx" in joined
    assert "transport_errors" in joined
    assert "worker_did_no_useful_work" in joined
    assert "journal_mode_mismatch" in joined
    assert "visibility_over_5s" in joined


def test_latency_collector_metrics_and_conflict_split() -> None:
    col = LatencyCollector()
    for ms in (10.0, 20.0, 30.0, 40.0, 100.0):
        col.record_raw("add_blocker", ms, 200)
    col.record_raw("add_blocker", 15.0, 409, "version_conflict")
    col.record_raw("add_blocker", 12.0, 403, "forbidden")
    summary = col.summary(duration_seconds=2.0)
    assert summary["total_success"] == 5
    assert summary["throughput_ops_s"] == 2.5
    assert summary["expected_conflicts"] == {"add_blocker:409:version_conflict": 1}
    assert summary["unexpected_4xx"] == {"add_blocker:403:forbidden": 1}
    assert summary["operations"]["add_blocker"]["p99_ms"] == 100.0
    assert summary["error_rate"] > 0


def test_offline_env_and_isolated_db_storage(tmp_path: Path) -> None:
    env = sanitize_offline_env({"GIGACHAT_CREDENTIALS": "real-secret", "OPENROUTER_API_KEY": "sk"})
    assert env["GIGACHAT_CREDENTIALS"] == ""
    assert env["OPENROUTER_API_KEY"] == ""

    d1 = prepare_isolated_run_dir(tmp_path)
    d2 = prepare_isolated_run_dir(tmp_path)
    assert d1 != d2 and d1.is_dir() and d2.is_dir()

    db = d1 / "sample.sqlite3"
    db.write_bytes(b"1234")
    Path(str(db) + "-wal").write_bytes(b"123456")
    Path(str(db) + "-shm").write_bytes(b"12")
    storage = compute_storage_bytes(db)
    assert storage == {"db_bytes": 4, "wal_bytes": 6, "shm_bytes": 2, "total_storage_bytes": 12}


def test_ops_doc_covers_all_124_sqlite_v45_tables() -> None:
    repo_root = TESTS_DIR.parent
    import sqlite3
    import tempfile

    from backend.database.store import Database

    with tempfile.TemporaryDirectory() as td:
        db_file = Path(td) / "inv.sqlite3"
        Database(str(db_file)).initialize()
        conn = sqlite3.connect(db_file)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
        finally:
            conn.close()
    assert len(tables) == 124
    ops_text = (repo_root / "docs" / "OPERATIONS_BACKUP_RETENTION_DRAFT.md").read_text(
        encoding="utf-8"
    )
    documented = set(re.findall(r"`([a-z][a-z0-9_]+)`", ops_text))
    missing = sorted(tables - documented)
    assert missing == [], f"Undocumented SQLite tables: {missing}"


def test_openapi_dr003_nullable_dates_flag_is_narrow() -> None:
    base = _sample_spec()
    base["components"]["schemas"]["Item"]["properties"]["deadline"] = {"type": "string"}
    curr = copy.deepcopy(base)
    curr["components"]["schemas"]["Item"]["properties"]["deadline"] = {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    _, strict_errs = compare_openapi_compatibility(base, curr)
    assert any("deadline" in e for e in strict_errs)
    _, allowed_errs = compare_openapi_compatibility(base, curr, allow_dr003_nullable_dates=True)
    assert allowed_errs == []
    # Non-calendar field must still fail even when the DR-003 flag is enabled
    curr["components"]["schemas"]["Item"]["properties"]["id"] = {
        "anyOf": [{"type": "string"}, {"type": "null"}]
    }
    _, still_bad = compare_openapi_compatibility(base, curr, allow_dr003_nullable_dates=True)
    assert any(".id:" in e for e in still_bad)
