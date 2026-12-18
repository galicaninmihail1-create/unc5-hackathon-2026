"""Export tombstones or apply a trusted registry to a closed, restored SQLite database."""

import argparse
import json
from pathlib import Path
from time import time
from uuid import UUID

from backend.database.store import Database
from backend.services import restore_privacy
from backend.services.account_lifecycle import erase
from backend.services.external_processing import compact_dialogue_context
from backend.services.hako_memory import clear_retired_text

FORMAT = "hakai-account-tombstones-1"


def export_registry(db: Database) -> dict:
    with db.transaction() as repo:
        rows = repo.connection.execute(
            "SELECT user_id,deleted_at FROM account_tombstones ORDER BY user_id"
        ).fetchall()
        return restore_privacy.complete_registry(
            repo.connection,
            {
                "format": FORMAT,
                "accounts": [{"user_id": actor, "deleted_at": at} for actor, at in rows],
            },
        )


def apply_registry(db: Database, registry: dict, *, require_complete: bool = False) -> int:
    """Legacy account-only input is for explicit erasure, never for opening a backup."""
    if (
        not isinstance(registry, dict)
        or not {"format", "accounts"} <= set(registry)
        or registry["format"] != FORMAT
        or not isinstance(registry["accounts"], list)
    ):
        raise ValueError("Invalid deletion registry")
    entries = {}
    for item in registry["accounts"]:
        if not isinstance(item, dict) or set(item) != {"user_id", "deleted_at"}:
            raise ValueError("Invalid deletion entry")
        actor, at = item["user_id"], item["deleted_at"]
        if not isinstance(actor, str) or str(UUID(actor)) != actor:
            raise ValueError("Invalid account identifier")
        if type(at) is not int or not 0 < at < 2**63:
            raise ValueError("Invalid deletion timestamp")
        entries[actor] = min(at, entries.get(actor, at))
    complete = require_complete or set(registry) != {"format", "accounts"}
    with db.transaction(write=True) as repo:
        if complete:
            restore_privacy.verify(repo.connection, registry)
        for actor, at in sorted(entries.items()):
            erase(repo, actor, at)
        if complete:
            restore_privacy.reconcile(repo, registry, int(time()))
        if repo.connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Account lifecycle restore failed integrity check")
        if repo.connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("Account lifecycle restore left broken foreign keys")
    return len(entries)


def cleanup_transient_data(db: Database, now: int) -> dict[str, int]:
    day = 86400
    with db.transaction(write=True) as repo:
        conn = repo.connection
        exports = conn.execute(
            "DELETE FROM personal_data_exports WHERE expires_at<=? OR revoked_at IS NOT NULL",
            (now,),
        ).rowcount
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 39:
            exports += conn.execute(
                "DELETE FROM package_receipts WHERE expires_at<=? OR revoked_at IS NOT NULL",
                (now,),
            ).rowcount
        context = compact_dialogue_context(conn, now - day)
        retired = clear_retired_text(conn)
        usage = conn.execute(
            """DELETE FROM ai_usage WHERE reserved_at<=? AND
            (completed_at<=? OR (completed_at IS NULL AND NOT EXISTS (
                 SELECT 1 FROM ai_jobs j WHERE j.id=ai_usage.job_id AND j.state='running'
                 AND j.attempt_token=ai_usage.attempt_token AND j.lease_until>?
            )))""",
            (now - 30 * day, now - 30 * day, now),
        ).rowcount
        audit = conn.execute(
            "DELETE FROM security_audit WHERE occurred_at<=?", (now - 90 * day,)
        ).rowcount
        attempts = conn.execute("DELETE FROM auth_attempts WHERE expires_at<=?", (now,)).rowcount
    return {
        "exports": exports,
        "ai_context": context,
        "ai_usage": usage,
        "auth_attempts": attempts,
        "security_audit": audit,
        "retired_memory": retired,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("export")
    commands.add_parser("cleanup")
    restore = commands.add_parser("apply")
    restore.add_argument("--registry", required=True, type=Path)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Provide an existing SQLite database")
    db = Database(str(args.db))
    db.initialize()
    if args.action == "export":
        print(json.dumps(export_registry(db), indent=2))
    elif args.action == "cleanup":
        print(json.dumps(cleanup_transient_data(db, int(time())), sort_keys=True))
    else:
        with args.registry.open(encoding="utf-8") as file:
            count = apply_registry(db, json.load(file), require_complete=True)
        print(f"Applied deletion records: {count}")


if __name__ == "__main__":
    main()
