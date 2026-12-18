"""Tests for DR-018 offline operations runner and Windows worker signals (A05/follow-up)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import signal
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from test_auth import browser, register
from test_memberships import create

from backend.config import Settings
from backend.database.store import SCHEMA_VERSION
from backend.main import create_app
from backend.services.hako_worker import _install_signal_handlers
from scripts.ops_dr018 import (
    apply_retention,
    cleanup_storage,
    create_backup,
    main,
    redact_secrets,
    verify_attachment_consistency,
    verify_restore,
)


def _seed_project(db_path: Path) -> tuple[str, str]:
    app = create_app(Settings(database_path=str(db_path)))
    with browser(app) as client:
        user = register(client, "ops_lead").json()
        project_url = create(client, "Ops Project")
    project_id = project_url.rstrip("/").rsplit("/", 1)[-1]
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    finally:
        conn.close()
    return user["id"], project_id


def test_dr018_backup_restore_and_tombstone_replay(tmp_path: Path) -> None:
    db_path = tmp_path / "app.sqlite3"
    backup_dir = tmp_path / "backups"
    user_id, project_id = _seed_project(db_path)

    manifest = create_backup(db_path, backup_dir, tag="20261211T120000Z")
    assert manifest["ok"] is True
    assert manifest["db_stats"]["user_version"] == SCHEMA_VERSION == 45
    assert manifest["db_stats"]["table_count"] == 124
    assert manifest["db_stats"]["integrity_check"] == "ok"
    assert manifest["db_stats"]["foreign_key_errors"] == 0

    tombstones = tmp_path / "tombstones.jsonl"
    tombstones.write_text(
        json.dumps({"kind": "project", "id": project_id})
        + "\n"
        + json.dumps({"kind": "user", "id": user_id})
        + "\n",
        encoding="utf-8",
    )

    backup_file = backup_dir / manifest["backup_file"]
    report = verify_restore(
        backup_file,
        tombstones_file=tombstones,
        expected_sha256=manifest["sha256"],
    )
    assert report["ok"] is True
    assert report["checksum_ok"] is True
    assert report["tombstone_replay"]["applied"] == 2
    assert report["tombstone_replay"]["errors"] == 0
    assert report["tombstone_replay"]["complete"] is True
    assert report["db_stats"]["integrity_check"] == "ok"
    assert report["db_stats"]["foreign_key_errors"] == 0

    bad_report = verify_restore(backup_file, tombstones_file=tombstones, expected_sha256="0" * 64)
    assert bad_report["ok"] is False
    assert bad_report["checksum_ok"] is False


def test_dr018_verify_restore_fails_closed_on_missing_or_unsupported_tombstones(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "app.sqlite3"
    backup_dir = tmp_path / "backups"
    user_id, project_id = _seed_project(db_path)
    manifest = create_backup(db_path, backup_dir, tag="fc")
    backup_file = backup_dir / manifest["backup_file"]

    # 1. Missing mandatory tombstones argument -> fail closed
    rep_none = verify_restore(backup_file)
    assert rep_none["ok"] is False
    assert "tombstones_file_required" in rep_none["failure_reasons"]

    # 2. Specified tombstones path does not exist -> fail closed
    missing_path = tmp_path / "does_not_exist.jsonl"
    rep_missing = verify_restore(backup_file, tombstones_file=missing_path)
    assert rep_missing["ok"] is False
    assert rep_missing["tombstone_replay"]["file_present"] is False
    assert "tombstones_file_missing" in rep_missing["failure_reasons"]
    assert (
        main(
            ["verify-restore", "--backup-file", str(backup_file), "--tombstones", str(missing_path)]
        )
        == 1
    )

    # 3. Unsupported tombstone kind (e.g. "memory") -> fail closed, no partial replay
    unsupported_file = tmp_path / "unsupported.jsonl"
    unsupported_file.write_text(
        json.dumps({"kind": "project", "id": project_id})
        + "\n"
        + json.dumps({"kind": "memory", "id": str(uuid4())})
        + "\n",
        encoding="utf-8",
    )
    rep_unsup = verify_restore(backup_file, tombstones_file=unsupported_file)
    assert rep_unsup["ok"] is False
    assert rep_unsup["tombstone_replay"]["complete"] is False
    assert "memory" in rep_unsup["tombstone_replay"]["unsupported_kinds"]
    assert rep_unsup["tombstone_replay"]["applied"] == 0

    # 4. Malformed JSON line -> fail closed
    bad_json = tmp_path / "bad.jsonl"
    bad_json.write_text("{not-json\n", encoding="utf-8")
    rep_bad = verify_restore(backup_file, tombstones_file=bad_json)
    assert rep_bad["ok"] is False
    assert rep_bad["tombstone_replay"]["complete"] is False

    # 5. Incomplete replay (aborted DELETE inside backup) -> fail closed, atomic rollback
    blocked_bk = tmp_path / "blocked_backup.sqlite3"
    blocked_bk.write_bytes(backup_file.read_bytes())
    conn = sqlite3.connect(blocked_bk)
    try:
        with conn:
            conn.execute(
                "CREATE TRIGGER block_proj_del BEFORE DELETE ON projects "
                "BEGIN SELECT RAISE(ABORT, 'blocked_delete'); END"
            )
    finally:
        conn.close()
    inc_file = tmp_path / "inc.jsonl"
    inc_file.write_text(
        json.dumps({"kind": "user", "id": user_id})
        + "\n"
        + json.dumps({"kind": "project", "id": project_id})
        + "\n",
        encoding="utf-8",
    )
    rep_inc = verify_restore(blocked_bk, tombstones_file=inc_file)
    assert rep_inc["ok"] is False
    assert rep_inc["tombstone_replay"]["complete"] is False
    assert rep_inc["tombstone_replay"]["applied"] == 0


def test_dr018_cleanup_preserves_attachments_referenced_outside_task_result_evidence(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "refs.sqlite3"
    user_id, project_id = _seed_project(db_path)

    case_bytes = b"case-document-payload"
    case_sha = hashlib.sha256(case_bytes).hexdigest()
    tech_bytes = b"technical-evidence-payload"
    tech_sha = hashlib.sha256(tech_bytes).hexdigest()
    artifact_bytes = b"artifact-blob-payload"
    artifact_sha = hashlib.sha256(artifact_bytes).hexdigest()
    orphan_bytes = b"truly-unreferenced-orphan"
    orphan_sha = hashlib.sha256(orphan_bytes).hexdigest()

    now_iso = "2026-12-12T10:00:00+00:00"
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                """INSERT INTO case_versions
                   (id, project_id, version, author_id, created_at,
                    source_type, filename, sha256, original, extraction)
                   VALUES (?, ?, 1, ?, ?, 'pdf', 'case.pdf', ?, ?, '{}')""",
                (str(uuid4()), project_id, user_id, now_iso, case_sha, case_bytes),
            )
            conn.execute(
                """INSERT INTO technical_revisions
                   (id, project_id, resource_id, kind, version, state,
                    author_id, created_at, data, reason)
                   VALUES (?, ?, ?, 'workspace', 1, 'draft', ?, ?, ?, 'ops-test')""",
                (
                    str(uuid4()),
                    project_id,
                    str(uuid4()),
                    user_id,
                    now_iso,
                    json.dumps({"evidence_sha256": tech_sha}),
                ),
            )
            conn.execute(
                """INSERT INTO artifacts (project_id, kind, version, updated_at, data)
                   VALUES (?, 'custom', 1, ?, ?)""",
                (project_id, now_iso, json.dumps({"sha256": artifact_sha})),
            )
    finally:
        conn.close()

    att_dir = tmp_path / "attachments"
    att_dir.mkdir()
    case_file = att_dir / f"{case_sha}.bin"
    tech_file = att_dir / "human_readable_tech.log"  # named by filename, matched by content sha256
    art_file = att_dir / f"{artifact_sha}.dat"
    orphan_file = att_dir / f"{orphan_sha}.bin"
    case_file.write_bytes(case_bytes)
    tech_file.write_bytes(tech_bytes)
    art_file.write_bytes(artifact_bytes)
    orphan_file.write_bytes(orphan_bytes)

    res = cleanup_storage(db_path, attachments_dir=att_dir)
    assert res["ok"] is True
    assert res["destructive_cleanup_allowed"] is True
    assert case_file.exists()
    assert tech_file.exists()
    assert art_file.exists()
    assert not orphan_file.exists()
    assert res["removed_orphan_attachments"] == [orphan_file.name]


def test_dr018_cleanup_refuses_destructive_delete_on_unknown_schema_or_incomplete_inventory(
    tmp_path: Path,
) -> None:
    # Case A: unknown extra table in DB -> refuse destructive cleanup
    db_unknown = tmp_path / "unknown_table.sqlite3"
    _seed_project(db_unknown)
    conn = sqlite3.connect(db_unknown)
    try:
        with conn:
            conn.execute("CREATE TABLE custom_future_attachments (id TEXT, sha256 TEXT)")
    finally:
        conn.close()

    att_dir = tmp_path / "att_a"
    att_dir.mkdir()
    candidate = att_dir / "deadbeef.bin"
    candidate.write_bytes(b"do-not-delete")

    res_a = cleanup_storage(db_unknown, attachments_dir=att_dir)
    assert res_a["ok"] is False
    assert res_a["destructive_cleanup_allowed"] is False
    assert res_a["removed_orphan_attachments"] == []
    assert any("unknown_tables:custom_future_attachments" in r for r in res_a["refusal_reasons"])
    assert candidate.exists()

    # Case B: unknown PRAGMA user_version -> refuse destructive cleanup
    db_ver = tmp_path / "future_ver.sqlite3"
    _seed_project(db_ver)
    conn = sqlite3.connect(db_ver)
    try:
        with conn:
            conn.execute("PRAGMA user_version = 99")
    finally:
        conn.close()
    res_b = cleanup_storage(db_ver, attachments_dir=att_dir)
    assert res_b["ok"] is False
    assert res_b["destructive_cleanup_allowed"] is False
    assert any("unsupported_schema_version:99" in r for r in res_b["refusal_reasons"])
    assert candidate.exists()

    # Case C: corrupted JSON in strict JSON column -> refuse destructive cleanup
    db_corrupt = tmp_path / "corrupt_json.sqlite3"
    _, project_id = _seed_project(db_corrupt)
    conn = sqlite3.connect(db_corrupt)
    try:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        with conn:
            conn.execute(
                """INSERT INTO artifacts (project_id, kind, version, updated_at, data)
                   VALUES (?, 'broken', 1, '2026-12-12T10:00:00+00:00', '{invalid-json')""",
                (project_id,),
            )
    finally:
        conn.close()
    res_c = cleanup_storage(db_corrupt, attachments_dir=att_dir)
    assert res_c["ok"] is False
    assert res_c["inventory_complete"] is False
    assert res_c["destructive_cleanup_allowed"] is False
    assert candidate.exists()


def test_dr018_backup_and_restore_attachment_consistency(tmp_path: Path) -> None:
    db_path = tmp_path / "consistent.sqlite3"
    backup_dir = tmp_path / "backups"
    att_dir = tmp_path / "attachments"
    att_dir.mkdir()
    user_id, project_id = _seed_project(db_path)

    payload = b"external-case-binary"
    payload_sha = hashlib.sha256(payload).hexdigest()
    now_iso = "2026-12-12T10:00:00+00:00"
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                """INSERT INTO case_versions
                   (id, project_id, version, author_id, created_at,
                    source_type, filename, sha256, original, extraction)
                   VALUES (?, ?, 1, ?, ?, 'pdf', 'ext.pdf', ?, ?, '{}')""",
                (str(uuid4()), project_id, user_id, now_iso, payload_sha, b""),
            )
    finally:
        conn.close()

    # Missing external attachment must fail consistency check
    missing_check = verify_attachment_consistency(db_path, att_dir)
    assert missing_check["consistent"] is False
    assert payload_sha in missing_check["missing_files"]

    incomplete = create_backup(db_path, backup_dir, tag="missing")
    assert incomplete["ok"] is False
    assert "attachments_directory_required" in incomplete["attachment_consistency"]["reasons"]

    # Place valid external file -> backup & verify_restore succeed
    ext_file = att_dir / f"{payload_sha}.bin"
    ext_file.write_bytes(payload)
    empty_tombstones = tmp_path / "empty.jsonl"
    empty_tombstones.write_text("", encoding="utf-8")

    manifest = create_backup(db_path, backup_dir, tag="att", attachments_dir=att_dir)
    assert manifest["ok"] is True
    assert manifest["attachment_consistency"]["consistent"] is True
    assert manifest["attachments_manifest"][ext_file.name] == payload_sha

    backup_file = backup_dir / manifest["backup_file"]
    ok_restore = verify_restore(
        backup_file,
        tombstones_file=empty_tombstones,
        expected_sha256=manifest["sha256"],
        attachments_dir=att_dir,
    )
    assert ok_restore["ok"] is True
    assert ok_restore["attachment_consistency"]["consistent"] is True

    # Corrupt external attachment after backup -> verify_restore must fail closed
    ext_file.write_bytes(b"tampered-bytes")
    bad_restore = verify_restore(
        backup_file,
        tombstones_file=empty_tombstones,
        expected_sha256=manifest["sha256"],
        attachments_dir=att_dir,
    )
    assert bad_restore["ok"] is False
    assert bad_restore["attachment_consistency"]["consistent"] is False
    assert ext_file.name in bad_restore["attachment_consistency"]["corrupted_files"]


def test_dr018_retention_30d(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    now = time.time()

    old_db = backup_dir / "backup-20261001T000000Z.sqlite3"
    old_mf = backup_dir / "backup-20261001T000000Z.manifest.json"
    fresh_db = backup_dir / "backup-20261210T000000Z.sqlite3"
    other = backup_dir / "notes.txt"
    for fp in (old_db, old_mf, fresh_db, other):
        fp.write_text("x", encoding="utf-8")

    old_ts = now - 35 * 86400
    os.utime(old_db, (old_ts, old_ts))
    os.utime(old_mf, (old_ts, old_ts))

    res = apply_retention(backup_dir, retention_days=30, now=now)
    assert sorted(res["deleted"]) == [old_mf.name, old_db.name]
    assert res["kept"] == [fresh_db.name]
    assert not old_db.exists() and not old_mf.exists()
    assert fresh_db.exists() and other.exists()


def test_dr018_cleanup_wal_freelist_temp_and_orphans(tmp_path: Path) -> None:
    db_path = tmp_path / "clean.sqlite3"
    _seed_project(db_path)

    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute("CREATE TABLE _ops_pad (payload TEXT)")
            conn.executemany(
                "INSERT INTO _ops_pad (payload) VALUES (?)",
                [("x" * 4000,) for _ in range(40)],
            )
            conn.execute("DROP TABLE _ops_pad")
    finally:
        conn.close()

    temp_dir = tmp_path / "tmp_work"
    temp_dir.mkdir()
    stale_tmp = temp_dir / "stale.tmp"
    fresh_tmp = temp_dir / "fresh.tmp"
    stale_tmp.write_text("old", encoding="utf-8")
    fresh_tmp.write_text("new", encoding="utf-8")
    now = time.time()
    os.utime(stale_tmp, (now - 7200, now - 7200))

    att_dir = tmp_path / "attachments"
    att_dir.mkdir()
    orphan = att_dir / "deadbeef0000.bin"
    orphan.write_bytes(b"orphan-blob")

    res = cleanup_storage(
        db_path,
        temp_dir=temp_dir,
        attachments_dir=att_dir,
        temp_max_age_seconds=3600,
        now=now,
    )
    assert res["ok"] is True
    assert res["integrity_after"] == "ok"
    assert res["freelist_before"] > 0
    assert res["freelist_after"] == 0
    assert res["removed_temp"] == ["stale.tmp"]
    assert fresh_tmp.exists()
    assert res["removed_orphan_attachments"] == ["deadbeef0000.bin"]


def test_dr018_secret_free_logging_and_cli(tmp_path: Path, capsys) -> None:
    raw = (
        "Authorization: Bearer "
        + "syntheticToken123456"
        + " GIGACHAT_CREDENTIALS=abc999 "
        + "sk-"
        + "synthetic1234567890"
    )
    redacted = redact_secrets(raw)
    assert "syntheticToken123456" not in redacted
    assert "abc999" not in redacted
    assert "sk-" + "synthetic1234567890" not in redacted

    db_path = tmp_path / "cli.sqlite3"
    backup_dir = tmp_path / "bk"
    _seed_project(db_path)
    rc = main(["backup", "--db", str(db_path), "--backup-dir", str(backup_dir), "--tag", "cli"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["db_stats"]["integrity_check"] == "ok"


def test_hako_worker_signal_handlers_windows_fallback(monkeypatch) -> None:
    installed: dict[int, object] = {}

    class DummyLoop:
        def add_signal_handler(self, signum, callback):
            raise NotImplementedError

        def call_soon_threadsafe(self, callback):
            callback()

    def fake_signal(signum, handler):
        installed[signum] = handler

    monkeypatch.setattr(signal, "signal", fake_signal)
    stop = asyncio.Event()
    _install_signal_handlers(DummyLoop(), stop)  # type: ignore[arg-type]
    assert signal.SIGINT in installed and signal.SIGTERM in installed
    handler = installed[signal.SIGTERM]
    assert callable(handler)
    handler(signal.SIGTERM, None)
    assert stop.is_set()
