"""Portable guest identities use the existing user and session records."""

from sqlite3 import Connection

GUEST_SCHEMA = """CREATE TABLE guest_identities (
    user_id TEXT PRIMARY KEY NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recovery_hash TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
)"""


def is_guest(conn: Connection, user_id: str) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 28 and (
        conn.execute("SELECT 1 FROM guest_identities WHERE user_id=?", (user_id,)).fetchone()
        is not None
    )
