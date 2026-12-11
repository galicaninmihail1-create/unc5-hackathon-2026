"""Tests for DR-018 offline operations runner (A05)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from test_auth import browser, register
from test_memberships import create

from backend.config import Settings
from backend.database.store import SCHEMA_VERSION
from backend.main import create_app
from scripts.ops_dr018 import (
    apply_retention,
    cleanup_storage,
    create_backup,
    main,
    redact_secrets,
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
    assert manifest["db_stats"]["user_version"] == SCHEMA_VERSION == 17
    assert manifest["db_stats"]["table_count"] == 61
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
    assert report["db_stats"]["integrity_check"] == "ok"
    assert report["db_stats"]["foreign_key_errors"] == 0

    bad_report = verify_restore(backup_file, expected_sha256="0" * 64)
    assert bad_report["ok"] is False
    assert bad_report["checksum_ok"] is False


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
    assert res["integrity_after"] == "ok"
    assert res["freelist_before"] > 0
    assert res["freelist_after"] == 0
    assert res["removed_temp"] == ["stale.tmp"]
    assert fresh_tmp.exists()
    assert res["removed_orphan_attachments"] == ["deadbeef0000.bin"]


def test_dr018_secret_free_logging_and_cli(tmp_path: Path, capsys) -> None:
    raw = (
        "Authorization: Bearer superSecretToken123456 GIGACHAT_CREDENTIALS=abc999 sk-live1234567890"
    )
    redacted = redact_secrets(raw)
    assert "superSecretToken123456" not in redacted
    assert "abc999" not in redacted
    assert "sk-live1234567890" not in redacted

    db_path = tmp_path / "cli.sqlite3"
    backup_dir = tmp_path / "bk"
    _seed_project(db_path)
    rc = main(["backup", "--db", str(db_path), "--backup-dir", str(backup_dir), "--tag", "cli"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["db_stats"]["integrity_check"] == "ok"
