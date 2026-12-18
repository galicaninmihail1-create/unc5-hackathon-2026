"""DR-018 offline ops runner: fail-closed restore, inventory-checked cleanup, consistency."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXPECTED_SCHEMA_VERSION = 45
SUPPORTED_TOMBSTONE_KINDS = frozenset({"project", "user", "session"})
SHA256_RE = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{64})(?![0-9a-fA-F])")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

KNOWN_V45_TABLES = frozenset(
    {
        "account_tombstones",
        "addressed_access",
        "ai_job_requests",
        "ai_jobs",
        "ai_proposals",
        "ai_usage",
        "artifacts",
        "auth_attempts",
        "avatar_profiles",
        "case_versions",
        "ceremonies",
        "chat_admissions",
        "chat_answer_jobs",
        "chat_messages",
        "chat_mini_actions",
        "chat_mini_questions",
        "chat_team_answer_basis",
        "chat_threads",
        "coach_replies",
        "critical_review_decisions",
        "critical_review_requests",
        "defense_records",
        "direction_profiles",
        "discussion_admission_bases",
        "discussion_answer_jobs",
        "discussion_ballots",
        "discussion_commands",
        "discussion_dispute_materials",
        "discussion_dispute_requests",
        "discussion_dispute_reviews",
        "discussion_dispute_rounds",
        "discussion_dispute_settlements",
        "discussion_excerpt_grants",
        "discussion_excerpt_recipients",
        "discussion_messages",
        "discussion_moderation",
        "discussion_periods",
        "discussion_proposals",
        "discussion_result_audience",
        "discussion_result_sources",
        "discussion_results",
        "discussion_review_actions",
        "discussions",
        "external_processing_consents",
        "external_processing_receipts",
        "external_processing_requests",
        "governance_ballots",
        "governance_commands",
        "governance_consents",
        "governance_delegations",
        "governance_proposals",
        "guest_identities",
        "hako_actor_turns",
        "hako_diagnostic_attempts",
        "hako_memory_decisions",
        "hako_memory_revisions",
        "hako_queue_turns",
        "hako_tool_profiles",
        "invitation_redemptions",
        "invitations",
        "launch_requests",
        "launch_versions",
        "lobby_revisions",
        "membership_events",
        "mentor_feedback",
        "mentor_feedback_marks",
        "mentor_overviews",
        "mentor_question_aliases",
        "mentor_questions",
        "milestone_confirmations",
        "notification_clock",
        "notification_settings",
        "notification_sources",
        "notifications",
        "package_receipts",
        "personal_data_exports",
        "personal_data_transfers",
        "plan_approval_requests",
        "plan_milestones",
        "plan_tasks",
        "plan_versions",
        "practice_actions",
        "practice_sessions",
        "presentation_choice",
        "privacy_revocations",
        "problem_merges",
        "problem_recurrences",
        "project_governance",
        "project_memberships",
        "project_outcomes",
        "project_sealed_archives",
        "projects",
        "requirement_confirmations",
        "requirement_ids",
        "requirement_revisions",
        "retained_history_proofs",
        "route_revisions",
        "security_audit",
        "sessions",
        "skill_profiles",
        "sprints",
        "support_actions",
        "sync_channels",
        "sync_events",
        "sync_membership_epochs",
        "sync_observations",
        "sync_pending",
        "sync_secret",
        "task_assignments",
        "task_blockers",
        "task_collaborators",
        "task_criterion_reviews",
        "task_dependencies",
        "task_execution_requests",
        "task_result_evidence",
        "task_result_revisions",
        "tasks",
        "technical_requests",
        "technical_revisions",
        "users",
        "work_focus",
        "work_focus_receipts",
        "work_review_schedule",
        "work_support",
    }
)

STRICT_JSON_COLUMNS: dict[str, tuple[str, ...]] = {
    "task_result_evidence": ("material",),
    "technical_revisions": ("data",),
    "artifacts": ("data",),
    "avatar_profiles": ("data",),
    "projects": ("data",),
    "tasks": ("data",),
    "launch_versions": ("data",),
    "plan_versions": ("data",),
}

SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        r"(?i)((?:api[_-]?key|secret|token|credentials|password|cookie)\s*[:=]\s*)([^\s,;\"']+)"
    ),
    re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
)


def redact_secrets(text: str) -> str:
    """Strip token/secret patterns so operational logs remain secret-free."""
    cleaned = text
    cleaned = SECRET_PATTERNS[0].sub(r"\1[REDACTED]", cleaned)
    cleaned = SECRET_PATTERNS[1].sub(r"\1[REDACTED]", cleaned)
    cleaned = SECRET_PATTERNS[2].sub("[REDACTED]", cleaned)
    cleaned = SECRET_PATTERNS[3].sub("[REDACTED]", cleaned)
    return cleaned


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [_redact_obj(item) for item in value]
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    return value


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_tokens_from_obj(value: Any, tokens: set[str], hashes: set[str]) -> None:
    if isinstance(value, str):
        for match in SHA256_RE.findall(value):
            low = match.lower()
            hashes.add(low)
            tokens.add(low)
    elif isinstance(value, list):
        for item in value:
            _extract_tokens_from_obj(item, tokens, hashes)
    elif isinstance(value, dict):
        for key, item in value.items():
            key_low = str(key).lower()
            if isinstance(item, str) and item.strip():
                if key_low in (
                    "sha256",
                    "evidence_sha256",
                    "filename",
                    "file_id",
                    "attachment_id",
                    "path",
                ):
                    cleaned = item.strip().lower()
                    tokens.add(cleaned)
                    tokens.add(Path(cleaned).name)
                    if SHA256_RE.fullmatch(cleaned):
                        hashes.add(cleaned)
            _extract_tokens_from_obj(item, tokens, hashes)


def collect_attachment_inventory(conn: sqlite3.Connection) -> dict[str, Any]:
    """Inventory all attachment/SHA-256 references across known v45 tables; fail closed on gaps."""
    user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    actual_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }

    reasons: list[str] = []
    unknown_tables = sorted(actual_tables - KNOWN_V45_TABLES)
    missing_tables = sorted(KNOWN_V45_TABLES - actual_tables)
    if user_version != EXPECTED_SCHEMA_VERSION:
        reasons.append(f"unsupported_schema_version:{user_version}")
    if unknown_tables:
        reasons.append(f"unknown_tables:{','.join(unknown_tables)}")
    if missing_tables:
        reasons.append(f"missing_tables:{','.join(missing_tables)}")

    schema_known = not reasons
    referenced_tokens: set[str] = set()
    referenced_hashes: set[str] = set()
    external_required_hashes: set[str] = set()
    parse_errors: list[str] = []

    if schema_known:
        # 1. Explicit attachment-bearing tables with inline BLOB vs externalized check
        for ev_id, material_raw, content_blob in conn.execute(
            "SELECT id, material, content FROM task_result_evidence"
        ):
            referenced_tokens.add(str(ev_id).lower())
            if material_raw is None:
                continue
            try:
                material = json.loads(material_raw)
            except Exception:
                parse_errors.append(f"invalid_json:task_result_evidence:{ev_id}")
                continue
            _extract_tokens_from_obj(material, referenced_tokens, referenced_hashes)
            sha = material.get("sha256") if isinstance(material, dict) else None
            if isinstance(sha, str) and SHA256_RE.fullmatch(sha.strip()):
                sha_low = sha.strip().lower()
                referenced_hashes.add(sha_low)
                referenced_tokens.add(sha_low)
                if content_blob is None or (len(content_blob) == 0 and sha_low != EMPTY_SHA256):
                    external_required_hashes.add(sha_low)

        for case_id, sha, filename, original_blob in conn.execute(
            "SELECT id, sha256, filename, original FROM case_versions"
        ):
            referenced_tokens.add(str(case_id).lower())
            if isinstance(filename, str) and filename.strip():
                referenced_tokens.add(filename.strip().lower())
            if isinstance(sha, str) and sha.strip():
                sha_low = sha.strip().lower()
                referenced_tokens.add(sha_low)
                if SHA256_RE.fullmatch(sha_low):
                    referenced_hashes.add(sha_low)
                    if original_blob is None or (
                        len(original_blob) == 0 and sha_low != EMPTY_SHA256
                    ):
                        external_required_hashes.add(sha_low)

        # 2. Scan all TEXT columns across all known v45 tables so no entity reference is missed
        for table in sorted(KNOWN_V45_TABLES):
            cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
            text_cols = [c[1] for c in cols if (c[2] or "").upper() in ("TEXT", "")]
            if not text_cols:
                continue
            strict_cols = set(STRICT_JSON_COLUMNS.get(table, ()))
            select_list = ", ".join(f'"{col}"' for col in text_cols)
            for row_idx, row in enumerate(conn.execute(f"SELECT {select_list} FROM {table}")):
                for col, val in zip(text_cols, row, strict=True):
                    if not isinstance(val, str) or not val:
                        continue
                    if col in strict_cols:
                        try:
                            parsed = json.loads(val)
                        except Exception:
                            parse_errors.append(f"invalid_json:{table}.{col}:row{row_idx}")
                            continue
                        _extract_tokens_from_obj(parsed, referenced_tokens, referenced_hashes)
                    else:
                        for match in SHA256_RE.findall(val):
                            low = match.lower()
                            referenced_hashes.add(low)
                            referenced_tokens.add(low)

    if parse_errors:
        reasons.extend(parse_errors)

    inventory_complete = schema_known and not parse_errors
    return {
        "schema_version": user_version,
        "schema_known": schema_known,
        "inventory_complete": inventory_complete,
        "unknown_tables": unknown_tables,
        "missing_tables": missing_tables,
        "parse_errors": parse_errors,
        "reasons": reasons,
        "referenced_tokens": referenced_tokens,
        "referenced_hashes": referenced_hashes,
        "external_required_hashes": external_required_hashes,
    }


def verify_attachment_consistency(
    db_path: Path,
    attachments_dir: Path,
    *,
    expected_manifest: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify consistency between SQLite DB references and external attachments directory."""
    reasons: list[str] = []
    if not db_path.is_file():
        return {
            "consistent": False,
            "reasons": ["db_file_missing"],
            "missing_files": [],
            "corrupted_files": [],
            "manifest_mismatches": [],
            "unreferenced_files": [],
            "attachments_manifest": {},
        }
    if not attachments_dir.is_dir():
        return {
            "consistent": False,
            "reasons": ["attachments_dir_missing"],
            "missing_files": [],
            "corrupted_files": [],
            "manifest_mismatches": [],
            "unreferenced_files": [],
            "attachments_manifest": {},
        }

    conn = sqlite3.connect(db_path)
    try:
        inv = collect_attachment_inventory(conn)
    finally:
        conn.close()

    if not inv["inventory_complete"]:
        reasons.extend(inv["reasons"])

    present_manifest: dict[str, str] = {}
    present_hashes: set[str] = set()
    corrupted_files: list[str] = []
    unreferenced_files: list[str] = []

    for fp in sorted(attachments_dir.iterdir()):
        if not fp.is_file():
            continue
        actual_sha = _sha256_file(fp).lower()
        present_manifest[fp.name] = actual_sha
        present_hashes.add(actual_sha)
        stem_low = fp.stem.lower()
        if SHA256_RE.fullmatch(stem_low) and stem_low != actual_sha:
            corrupted_files.append(fp.name)
        is_referenced = (
            stem_low in inv["referenced_tokens"]
            or fp.name.lower() in inv["referenced_tokens"]
            or actual_sha in inv["referenced_tokens"]
        )
        if inv["inventory_complete"] and not is_referenced:
            unreferenced_files.append(fp.name)

    missing_files = sorted(inv["external_required_hashes"] - present_hashes)

    manifest_mismatches: list[str] = []
    if expected_manifest is not None:
        for fname, exp_sha in sorted(expected_manifest.items()):
            cur_sha = present_manifest.get(fname)
            if cur_sha is None:
                manifest_mismatches.append(f"missing:{fname}")
            elif cur_sha != exp_sha.lower():
                manifest_mismatches.append(f"hash_mismatch:{fname}")

    if corrupted_files:
        reasons.append(f"corrupted_attachments:{','.join(corrupted_files)}")
    if missing_files:
        reasons.append(f"missing_external_attachments:{','.join(missing_files)}")
    if manifest_mismatches:
        reasons.append(f"manifest_mismatches:{','.join(manifest_mismatches)}")

    consistent = (
        inv["inventory_complete"]
        and not corrupted_files
        and not missing_files
        and not manifest_mismatches
    )
    return {
        "consistent": consistent,
        "schema_known": inv["schema_known"],
        "inventory_complete": inv["inventory_complete"],
        "reasons": reasons,
        "missing_files": missing_files,
        "corrupted_files": corrupted_files,
        "manifest_mismatches": manifest_mismatches,
        "unreferenced_files": unreferenced_files,
        "attachments_manifest": present_manifest,
    }


def _inspect_db(db_path: Path) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        freelist_count = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        tables = sorted(
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        )
        return {
            "user_version": user_version,
            "journal_mode": journal_mode,
            "integrity_check": integrity,
            "foreign_key_errors": len(fk_errors),
            "table_count": len(tables),
            "freelist_count": freelist_count,
            "page_count": page_count,
        }
    finally:
        conn.close()


def _check_inline_inventory(db_path: Path) -> dict[str, Any]:
    """Without an attachments directory all required files must be in SQLite."""
    with closing(sqlite3.connect(db_path)) as conn:
        inventory = collect_attachment_inventory(conn)
    reasons = list(inventory["reasons"])
    if inventory["external_required_hashes"]:
        reasons.append("attachments_directory_required")
    return {"consistent": not reasons, "reasons": reasons, "attachments_manifest": {}}


def create_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    tag: str | None = None,
    attachments_dir: Path | None = None,
) -> dict[str, Any]:
    """Perform a consistent SQLite online backup with SHA-256 and optional attachment manifest."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = tag or datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    out_db = backup_dir / f"backup-{stamp}.sqlite3"
    manifest_path = out_db.with_suffix(".manifest.json")
    if manifest_path.exists() or out_db.exists():
        raise FileExistsError(f"Backup already exists: {out_db.name}")

    # Publish a complete snapshot without replacing another writer's backup.
    with tempfile.TemporaryDirectory(dir=backup_dir, prefix=".snapshot-") as temp:
        tmp_db = Path(temp) / "snapshot.sqlite3"
        with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(tmp_db)) as dst:
            src.backup(dst)
        out_db.hardlink_to(tmp_db)

    stats = _inspect_db(out_db)
    consistency = (
        verify_attachment_consistency(out_db, attachments_dir)
        if attachments_dir is not None
        else _check_inline_inventory(out_db)
    )

    ok = (
        stats["integrity_check"] == "ok"
        and stats["foreign_key_errors"] == 0
        and consistency["consistent"]
    )
    manifest: dict[str, Any] = {
        "action": "backup",
        "ok": ok,
        "created_at": datetime.now(UTC).isoformat(),
        "backup_file": out_db.name,
        "size_bytes": out_db.stat().st_size,
        "sha256": _sha256_file(out_db),
        "db_stats": stats,
    }
    if attachments_dir is not None or not consistency["consistent"]:
        manifest["attachment_consistency"] = {
            k: v for k, v in consistency.items() if k != "attachments_manifest"
        }
        manifest["attachments_manifest"] = consistency["attachments_manifest"]

    with manifest_path.open("x", encoding="utf-8") as file:
        json.dump(manifest, file, indent=2)
    return manifest


def replay_tombstones(db_path: Path, tombstones_file: Path) -> dict[str, Any]:
    """Apply deletion tombstones atomically to an offline/restored DB; fail closed on any gap."""
    if not tombstones_file.is_file():
        return {
            "applied": 0,
            "processed": 0,
            "skipped": 0,
            "errors": 1,
            "unsupported_kinds": [],
            "error_details": [f"tombstones_file_missing:{tombstones_file.name}"],
            "file_present": False,
            "complete": False,
        }

    entries: list[tuple[int, str, str]] = []
    unsupported_kinds: list[str] = []
    error_details: list[str] = []

    raw_lines = tombstones_file.read_text(encoding="utf-8").splitlines()
    for line_no, raw_line in enumerate(raw_lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except Exception:
            error_details.append(f"line_{line_no}:invalid_json")
            continue
        if not isinstance(entry, dict):
            error_details.append(f"line_{line_no}:entry_not_object")
            continue
        kind = entry.get("kind")
        entity_id = entry.get("id")
        if not isinstance(kind, str) or not kind.strip():
            error_details.append(f"line_{line_no}:missing_kind")
            continue
        kind_clean = kind.strip()
        if kind_clean not in SUPPORTED_TOMBSTONE_KINDS:
            unsupported_kinds.append(kind_clean)
            error_details.append(f"line_{line_no}:unsupported_tombstone_kind:{kind_clean}")
            continue
        if not isinstance(entity_id, str) or not entity_id.strip():
            error_details.append(f"line_{line_no}:missing_id")
            continue
        entries.append((line_no, kind_clean, entity_id.strip()))

    if error_details:
        return {
            "applied": 0,
            "processed": len(entries),
            "skipped": 0,
            "errors": len(error_details),
            "unsupported_kinds": sorted(set(unsupported_kinds)),
            "error_details": error_details,
            "file_present": True,
            "complete": False,
        }

    applied = 0
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                for line_no, kind, entity_id in entries:
                    if kind == "project":
                        cur = conn.execute("DELETE FROM projects WHERE id = ?", (entity_id,))
                        rem = conn.execute(
                            "SELECT count(*) FROM projects WHERE id = ?", (entity_id,)
                        ).fetchone()[0]
                        if rem != 0:
                            raise RuntimeError(f"line_{line_no}:project_not_deleted:{entity_id}")
                    elif kind == "user":
                        conn.execute("DELETE FROM sessions WHERE user_id = ?", (entity_id,))
                        cur = conn.execute("DELETE FROM users WHERE id = ?", (entity_id,))
                        rem_u = conn.execute(
                            "SELECT count(*) FROM users WHERE id = ?", (entity_id,)
                        ).fetchone()[0]
                        rem_s = conn.execute(
                            "SELECT count(*) FROM sessions WHERE user_id = ?", (entity_id,)
                        ).fetchone()[0]
                        if rem_u != 0 or rem_s != 0:
                            raise RuntimeError(f"line_{line_no}:user_not_deleted:{entity_id}")
                    elif kind == "session":
                        cur = conn.execute("DELETE FROM sessions WHERE id = ?", (entity_id,))
                        rem = conn.execute(
                            "SELECT count(*) FROM sessions WHERE id = ?", (entity_id,)
                        ).fetchone()[0]
                        if rem != 0:
                            raise RuntimeError(f"line_{line_no}:session_not_deleted:{entity_id}")
                    else:
                        raise RuntimeError(f"line_{line_no}:unsupported_tombstone_kind:{kind}")
                    applied += cur.rowcount
        except Exception as exc:
            error_details.append(f"replay_failed:{type(exc).__name__}:{exc}")
            applied = 0
    finally:
        conn.close()

    complete = len(error_details) == 0
    return {
        "applied": applied,
        "processed": len(entries),
        "skipped": 0,
        "errors": len(error_details),
        "unsupported_kinds": [],
        "error_details": error_details,
        "file_present": True,
        "complete": complete,
    }


def verify_restore(
    backup_file: Path,
    *,
    tombstones_file: Path | None = None,
    require_tombstones: bool = True,
    expected_sha256: str | None = None,
    attachments_dir: Path | None = None,
    expected_attachments_manifest: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Restore backup to temp DB, replay tombstones before access, verify DB & attachments."""
    if not backup_file.is_file():
        raise FileNotFoundError(f"Backup file not found: {backup_file}")
    actual_sha = _sha256_file(backup_file)
    failure_reasons: list[str] = []
    digests = [] if expected_sha256 is None else [expected_sha256]
    manifest_attachments = expected_attachments_manifest
    manifest_path = backup_file.with_suffix(".manifest.json")
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) or loaded.get("backup_file") != backup_file.name:
                raise ValueError
            if loaded.get("ok") is not True:
                failure_reasons.append("backup_incomplete")
            digest = loaded.get("sha256")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise ValueError
            digests.append(digest)
            if "attachments_manifest" in loaded:
                recorded = loaded["attachments_manifest"]
                if not isinstance(recorded, dict) or not all(
                    isinstance(v, str) and SHA256_RE.fullmatch(v) for v in recorded.values()
                ):
                    raise ValueError
                if manifest_attachments is not None and recorded != manifest_attachments:
                    failure_reasons.append("attachments_manifest_conflict")
                manifest_attachments = recorded
        except (OSError, ValueError):
            failure_reasons.append("backup_manifest_unreadable")

    checksum_ok = bool(digests) and all(actual_sha == value.lower() for value in digests)
    if not checksum_ok:
        failure_reasons.append("checksum_mismatch" if digests else "checksum_required")
    if manifest_attachments and attachments_dir is None:
        failure_reasons.append("attachments_directory_required")

    with tempfile.TemporaryDirectory(prefix="dr018-restore-") as td:
        restored = Path(td) / "restored.sqlite3"
        src = sqlite3.connect(backup_file)
        dst = sqlite3.connect(restored)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        if tombstones_file is not None:
            replay_report = replay_tombstones(restored, tombstones_file)
            if not replay_report["file_present"]:
                failure_reasons.append("tombstones_file_missing")
            if not replay_report["complete"]:
                failure_reasons.extend(
                    replay_report["error_details"] or ["tombstone_replay_failed"]
                )
        elif require_tombstones:
            replay_report = {
                "applied": 0,
                "processed": 0,
                "skipped": 0,
                "errors": 1,
                "unsupported_kinds": [],
                "error_details": ["tombstones_file_required"],
                "file_present": False,
                "complete": False,
            }
            failure_reasons.append("tombstones_file_required")
        else:
            replay_report = {
                "applied": 0,
                "processed": 0,
                "skipped": 0,
                "errors": 0,
                "unsupported_kinds": [],
                "error_details": [],
                "file_present": False,
                "complete": True,
            }

        stats = _inspect_db(restored)
        if stats["integrity_check"] != "ok":
            failure_reasons.append(f"integrity_check:{stats['integrity_check']}")
        if stats["foreign_key_errors"] != 0:
            failure_reasons.append(f"foreign_key_errors:{stats['foreign_key_errors']}")

        attachment_report: dict[str, Any] | None = None
        if attachments_dir is None:
            failure_reasons.extend(_check_inline_inventory(restored)["reasons"])
        else:
            attachment_report = verify_attachment_consistency(
                restored, attachments_dir, expected_manifest=manifest_attachments
            )
            if not attachment_report["consistent"]:
                failure_reasons.extend(attachment_report["reasons"])

    ok = len(failure_reasons) == 0
    result: dict[str, Any] = {
        "action": "verify_restore",
        "ok": ok,
        "failure_reasons": sorted(set(failure_reasons)),
        "checksum_ok": checksum_ok,
        "sha256": actual_sha,
        "tombstone_replay": replay_report,
        "db_stats": stats,
    }
    if attachment_report is not None:
        result["attachment_consistency"] = {
            k: v for k, v in attachment_report.items() if k != "attachments_manifest"
        }
    return result


def apply_retention(
    backup_dir: Path, *, retention_days: int = 30, now: float | None = None
) -> dict[str, Any]:
    """Delete backup snapshots and manifests older than retention_days."""
    if not backup_dir.is_dir():
        return {"action": "retention", "ok": True, "deleted": [], "kept": []}
    cutoff = (now if now is not None else time.time()) - retention_days * 86400
    deleted: list[str] = []
    kept: list[str] = []
    for path in sorted(backup_dir.iterdir()):
        if not path.is_file():
            continue
        is_snapshot = path.name.startswith("backup-") and (
            path.suffix == ".sqlite3" or path.name.endswith(".manifest.json")
        )
        if not is_snapshot:
            continue
        if path.stat().st_mtime < cutoff:
            path.unlink()
            deleted.append(path.name)
        else:
            kept.append(path.name)
    return {
        "action": "retention",
        "ok": True,
        "retention_days": retention_days,
        "deleted": deleted,
        "kept": kept,
    }


def cleanup_storage(
    db_path: Path,
    *,
    temp_dir: Path | None = None,
    attachments_dir: Path | None = None,
    temp_max_age_seconds: int = 3600,
    now: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Checkpoint WAL, VACUUM free pages, prune stale temp and verified orphan attachments.

    Refuses destructive attachment cleanup if DB schema is unknown or reference inventory
    is incomplete.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    before = _inspect_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        inv = collect_attachment_inventory(conn)
        wal_ckpt = None
        if not dry_run:
            wal_ckpt = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            conn.execute("VACUUM")
    finally:
        conn.close()
    after = _inspect_db(db_path)

    cur_now = now if now is not None else time.time()
    removed_temp: list[str] = []
    if temp_dir and temp_dir.is_dir():
        for fp in sorted(temp_dir.iterdir()):
            if fp.is_file() and (cur_now - fp.stat().st_mtime) >= temp_max_age_seconds:
                if not dry_run:
                    fp.unlink()
                removed_temp.append(fp.name)

    removed_orphans: list[str] = []
    refusal_reasons: list[str] = []
    destructive_cleanup_allowed = inv["schema_known"] and inv["inventory_complete"]

    if attachments_dir is not None:
        if not destructive_cleanup_allowed:
            refusal_reasons.extend(inv["reasons"] or ["incomplete_attachment_inventory"])
        elif attachments_dir.is_dir():
            for fp in sorted(attachments_dir.iterdir()):
                if not fp.is_file():
                    continue
                actual_sha = _sha256_file(fp).lower()
                is_referenced = (
                    fp.stem.lower() in inv["referenced_tokens"]
                    or fp.name.lower() in inv["referenced_tokens"]
                    or actual_sha in inv["referenced_tokens"]
                )
                if not is_referenced:
                    if not dry_run:
                        fp.unlink()
                    removed_orphans.append(fp.name)

    if wal_ckpt and wal_ckpt[0]:
        refusal_reasons.append("wal_checkpoint_busy")
    if after["foreign_key_errors"]:
        refusal_reasons.append("foreign_key_errors")
    ok = after["integrity_check"] == "ok" and not refusal_reasons
    return {
        "action": "cleanup",
        "ok": ok,
        "dry_run": dry_run,
        "schema_known": inv["schema_known"],
        "inventory_complete": inv["inventory_complete"],
        "destructive_cleanup_allowed": destructive_cleanup_allowed,
        "refusal_reasons": refusal_reasons,
        "wal_checkpoint": list(wal_ckpt) if wal_ckpt else None,
        "freelist_before": before["freelist_count"],
        "freelist_after": after["freelist_count"],
        "integrity_after": after["integrity_check"],
        "removed_temp": removed_temp,
        "removed_orphan_attachments": removed_orphans,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DR-018 SQLite ops runner.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bk = sub.add_parser("backup", help="Create online SQLite backup with manifest.")
    p_bk.add_argument("--db", type=Path, required=True)
    p_bk.add_argument("--backup-dir", type=Path, required=True)
    p_bk.add_argument("--tag", default=None)
    p_bk.add_argument("--attachments-dir", type=Path, default=None)

    p_vr = sub.add_parser(
        "verify-restore",
        help="Verify restore into temp DB with mandatory tombstone replay and attachment check.",
    )
    p_vr.add_argument("--backup-file", type=Path, required=True)
    p_vr.add_argument("--tombstones", type=Path, default=None)
    p_vr.add_argument("--allow-no-tombstones", action="store_true")
    p_vr.add_argument("--expected-sha256", default=None)
    p_vr.add_argument("--attachments-dir", type=Path, default=None)

    p_rt = sub.add_parser("retention", help="Prune backups older than retention days.")
    p_rt.add_argument("--backup-dir", type=Path, required=True)
    p_rt.add_argument("--days", type=int, default=30)

    p_cl = sub.add_parser("cleanup", help="WAL checkpoint, VACUUM, temp and orphan cleanup.")
    p_cl.add_argument("--db", type=Path, required=True)
    p_cl.add_argument("--temp-dir", type=Path, default=None)
    p_cl.add_argument("--attachments-dir", type=Path, default=None)
    p_cl.add_argument("--temp-max-age", type=int, default=3600)
    p_cl.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "backup":
        res = create_backup(
            args.db, args.backup_dir, tag=args.tag, attachments_dir=args.attachments_dir
        )
    elif args.cmd == "verify-restore":
        res = verify_restore(
            args.backup_file,
            tombstones_file=args.tombstones,
            require_tombstones=not args.allow_no_tombstones,
            expected_sha256=args.expected_sha256,
            attachments_dir=args.attachments_dir,
        )
    elif args.cmd == "retention":
        res = apply_retention(args.backup_dir, retention_days=args.days)
    else:
        res = cleanup_storage(
            args.db,
            temp_dir=args.temp_dir,
            attachments_dir=args.attachments_dir,
            temp_max_age_seconds=args.temp_max_age,
            dry_run=args.dry_run,
        )

    print(json.dumps(_redact_obj(res), indent=2, ensure_ascii=False))
    if not res.get("ok", True):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
