"""Export tombstones or apply a trusted registry to a closed, restored SQLite database."""

import argparse
import json
from pathlib import Path
from time import time
from uuid import UUID

from backend.database.store import Database
from backend.services.account_lifecycle import erase

FORMAT = "hakai-account-tombstones-1"


def export_registry(db: Database) -> dict:
    with db.transaction() as repo:
        rows = repo.connection.execute(
            "SELECT user_id,deleted_at FROM account_tombstones ORDER BY user_id"
        ).fetchall()
    return {
        "format": FORMAT,
        "accounts": [{"user_id": actor, "deleted_at": at} for actor, at in rows],
    }


def apply_registry(db: Database, registry: dict) -> int:
    if (
        not isinstance(registry, dict)
        or set(registry) != {"format", "accounts"}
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
    with db.transaction(write=True) as repo:
        for actor, at in sorted(entries.items()):
            erase(repo, actor, at)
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
        context = conn.execute(
            """UPDATE ai_jobs
               SET input=json_remove(input,'$.help_request','$.projection_digest','$.source_time')
               WHERE operation='conversation' AND state NOT IN ('queued','running')
                 AND finished_at<=? AND
                 (json_type(input,'$.help_request') IS NOT NULL
                  OR json_type(input,'$.projection_digest') IS NOT NULL
                  OR json_type(input,'$.source_time') IS NOT NULL)""",
            (now - day,),
        ).rowcount
        usage = conn.execute(
            "DELETE FROM ai_usage WHERE completed_at<=? AND reserved_at<=?",
            (now - 30 * day, now - 30 * day),
        ).rowcount
        attempts = conn.execute("DELETE FROM auth_attempts WHERE expires_at<=?", (now,)).rowcount
    return {"exports": exports, "ai_context": context, "ai_usage": usage, "auth_attempts": attempts}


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
            count = apply_registry(db, json.load(file))
        print(f"Applied deletion records: {count}")


if __name__ == "__main__":
    main()
