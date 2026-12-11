"""DR-018 offline ops runner: backup, restore, tombstones, retention, cleanup."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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


def create_backup(db_path: Path, backup_dir: Path, *, tag: str | None = None) -> dict[str, Any]:
    """Perform a consistent SQLite online backup with SHA-256 manifest."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = tag or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_db = backup_dir / f"backup-{stamp}.sqlite3"
    tmp_db = backup_dir / f".backup-{stamp}.tmp"

    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(tmp_db)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    tmp_db.replace(out_db)
    stats = _inspect_db(out_db)
    manifest = {
        "action": "backup",
        "created_at": datetime.now(UTC).isoformat(),
        "backup_file": out_db.name,
        "size_bytes": out_db.stat().st_size,
        "sha256": _sha256_file(out_db),
        "db_stats": stats,
    }
    manifest_path = out_db.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def replay_tombstones(db_path: Path, tombstones_file: Path) -> dict[str, Any]:
    """Apply deletion tombstones to an offline/restored DB before serving traffic."""
    if not tombstones_file.is_file():
        return {"applied": 0, "skipped": 0, "errors": 0, "file_present": False}

    applied = 0
    skipped = 0
    errors = 0
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            for raw_line in tombstones_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    kind = entry.get("kind")
                    entity_id = str(entry.get("id", "")).strip()
                    if not entity_id:
                        skipped += 1
                        continue
                    if kind == "project":
                        cur = conn.execute("DELETE FROM projects WHERE id = ?", (entity_id,))
                    elif kind == "user":
                        conn.execute("DELETE FROM sessions WHERE user_id = ?", (entity_id,))
                        cur = conn.execute("DELETE FROM users WHERE id = ?", (entity_id,))
                    elif kind == "session":
                        cur = conn.execute("DELETE FROM sessions WHERE id = ?", (entity_id,))
                    else:
                        skipped += 1
                        continue
                    applied += cur.rowcount
                except Exception:
                    errors += 1
    finally:
        conn.close()
    return {"applied": applied, "skipped": skipped, "errors": errors, "file_present": True}


def verify_restore(
    backup_file: Path,
    *,
    tombstones_file: Path | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Restore backup to temp DB, replay tombstones before access, verify integrity."""
    if not backup_file.is_file():
        raise FileNotFoundError(f"Backup file not found: {backup_file}")
    actual_sha = _sha256_file(backup_file)
    checksum_ok = expected_sha256 is None or actual_sha == expected_sha256

    with tempfile.TemporaryDirectory(prefix="dr018-restore-") as td:
        restored = Path(td) / "restored.sqlite3"
        src = sqlite3.connect(backup_file)
        dst = sqlite3.connect(restored)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        replay_report = (
            replay_tombstones(restored, tombstones_file)
            if tombstones_file is not None
            else {"applied": 0, "skipped": 0, "errors": 0, "file_present": False}
        )
        stats = _inspect_db(restored)

    ok = (
        checksum_ok
        and stats["integrity_check"] == "ok"
        and stats["foreign_key_errors"] == 0
        and replay_report["errors"] == 0
    )
    return {
        "action": "verify_restore",
        "ok": ok,
        "checksum_ok": checksum_ok,
        "sha256": actual_sha,
        "tombstone_replay": replay_report,
        "db_stats": stats,
    }


def apply_retention(
    backup_dir: Path, *, retention_days: int = 30, now: float | None = None
) -> dict[str, Any]:
    """Delete backup snapshots and manifests older than retention_days."""
    if not backup_dir.is_dir():
        return {"action": "retention", "deleted": [], "kept": []}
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
) -> dict[str, Any]:
    """Checkpoint WAL, VACUUM free pages, prune stale temp and orphan attachments."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    before = _inspect_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        wal_ckpt = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        conn.execute("VACUUM")
        referenced_hashes: set[str] = set()
        for (material_json,) in conn.execute("SELECT material FROM task_result_evidence"):
            try:
                sha = json.loads(material_json).get("sha256")
                if isinstance(sha, str) and sha:
                    referenced_hashes.add(sha)
            except Exception:
                continue
    finally:
        conn.close()
    after = _inspect_db(db_path)

    cur_now = now if now is not None else time.time()
    removed_temp: list[str] = []
    if temp_dir and temp_dir.is_dir():
        for fp in sorted(temp_dir.iterdir()):
            if fp.is_file() and (cur_now - fp.stat().st_mtime) >= temp_max_age_seconds:
                fp.unlink()
                removed_temp.append(fp.name)

    removed_orphans: list[str] = []
    if attachments_dir and attachments_dir.is_dir():
        for fp in sorted(attachments_dir.iterdir()):
            if (
                fp.is_file()
                and fp.stem not in referenced_hashes
                and fp.name not in referenced_hashes
            ):
                fp.unlink()
                removed_orphans.append(fp.name)

    return {
        "action": "cleanup",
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

    p_vr = sub.add_parser(
        "verify-restore",
        help="Verify restore into temp DB with optional tombstone replay.",
    )
    p_vr.add_argument("--backup-file", type=Path, required=True)
    p_vr.add_argument("--tombstones", type=Path, default=None)
    p_vr.add_argument("--expected-sha256", default=None)

    p_rt = sub.add_parser("retention", help="Prune backups older than retention days.")
    p_rt.add_argument("--backup-dir", type=Path, required=True)
    p_rt.add_argument("--days", type=int, default=30)

    p_cl = sub.add_parser("cleanup", help="WAL checkpoint, VACUUM, temp and orphan cleanup.")
    p_cl.add_argument("--db", type=Path, required=True)
    p_cl.add_argument("--temp-dir", type=Path, default=None)
    p_cl.add_argument("--attachments-dir", type=Path, default=None)
    p_cl.add_argument("--temp-max-age", type=int, default=3600)

    args = parser.parse_args(argv)
    if args.cmd == "backup":
        res = create_backup(args.db, args.backup_dir, tag=args.tag)
    elif args.cmd == "verify-restore":
        res = verify_restore(
            args.backup_file,
            tombstones_file=args.tombstones,
            expected_sha256=args.expected_sha256,
        )
    elif args.cmd == "retention":
        res = apply_retention(args.backup_dir, retention_days=args.days)
    else:
        res = cleanup_storage(
            args.db,
            temp_dir=args.temp_dir,
            attachments_dir=args.attachments_dir,
            temp_max_age_seconds=args.temp_max_age,
        )

    print(json.dumps(_redact_obj(res), indent=2, ensure_ascii=False))
    if args.cmd == "verify-restore" and not res.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
