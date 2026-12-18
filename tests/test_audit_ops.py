"""Offline DR-018 operational invariants, always on disposable SQLite copies."""

import sqlite3
from contextlib import closing

import pytest
from test_ops_dr018 import _seed_project

from scripts.ops_dr018 import cleanup_storage, create_backup, verify_restore


def test_cleanup_preview_preserves_pages_and_files(tmp_path):
    db = tmp_path / "app.sqlite3"
    _seed_project(db)
    with closing(sqlite3.connect(db)) as conn:
        with conn:
            conn.execute("CREATE TABLE scratch (value BLOB)")
            conn.execute("INSERT INTO scratch VALUES(zeroblob(65536))")
            conn.execute("DROP TABLE scratch")
    attachments = tmp_path / "attachments"
    attachments.mkdir()
    unused = attachments / "unused.txt"
    unused.write_bytes(b"sample")
    before = db.read_bytes()
    report = cleanup_storage(db, attachments_dir=attachments, dry_run=True)
    assert report["ok"] and report["dry_run"]
    assert report["freelist_before"] > 0
    assert report["freelist_after"] == report["freelist_before"]
    assert report["wal_checkpoint"] is None
    assert unused.exists() and db.read_bytes() == before


def test_backup_keeps_existing_snapshot_on_tag_collision(tmp_path):
    db = tmp_path / "app.sqlite3"
    _seed_project(db)
    parent = tmp_path / "backups"
    result = create_backup(db, parent, tag="daily")
    snapshot = parent / result["backup_file"]
    records = {p.name: p.read_bytes() for p in parent.iterdir()}
    with pytest.raises(FileExistsError):
        create_backup(db, parent, tag="daily")
    assert snapshot.is_file()
    assert {p.name: p.read_bytes() for p in parent.iterdir()} == records


def test_restore_uses_snapshot_manifest_and_checks_attachment_inventory(tmp_path):
    db = tmp_path / "app.sqlite3"
    _seed_project(db)
    parent = tmp_path / "backups"
    attachments = tmp_path / "attachments"
    attachments.mkdir()
    (attachments / "part.txt").write_bytes(b"sample")
    result = create_backup(db, parent, tag="daily", attachments_dir=attachments)
    snapshot = parent / result["backup_file"]
    markers = tmp_path / "deletions.jsonl"
    markers.write_text("", encoding="utf-8")
    assert verify_restore(snapshot, tombstones_file=markers, attachments_dir=attachments)["ok"]
    incomplete = verify_restore(snapshot, tombstones_file=markers)
    assert not incomplete["ok"]
    assert "attachments_directory_required" in incomplete["failure_reasons"]
    other = create_backup(db, parent, tag="archive")
    second = parent / other["backup_file"]
    with closing(sqlite3.connect(second)) as c, c:
        c.execute("PRAGMA application_id=42")
    changed = verify_restore(second, tombstones_file=markers)
    assert not changed["ok"] and not changed["checksum_ok"]
    assert "checksum_mismatch" in changed["failure_reasons"]

    detached = tmp_path / "detached.sqlite3"
    detached.write_bytes(snapshot.read_bytes())
    missing = verify_restore(detached, tombstones_file=markers)
    assert not missing["ok"] and "checksum_required" in missing["failure_reasons"]


def test_restore_requires_a_defined_deletion_identifier(tmp_path):
    db = tmp_path / "app.sqlite3"
    _seed_project(db)
    result = create_backup(db, tmp_path, tag="ids")
    markers = tmp_path / "deletions.jsonl"
    markers.write_text('{"kind":"project","id":null}\n', encoding="utf-8")
    report = verify_restore(tmp_path / result["backup_file"], tombstones_file=markers)
    assert not report["ok"] and not report["tombstone_replay"]["complete"]
    assert "line_1:missing_id" in report["failure_reasons"]
