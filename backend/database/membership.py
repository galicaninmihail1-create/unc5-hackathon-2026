"""SQLite v4 migration and project access query."""

import json
from sqlite3 import Connection
from time import time
from uuid import uuid4

MEMBERSHIP_SCHEMA = (
    """ALTER TABLE project_memberships ADD COLUMN state TEXT NOT NULL DEFAULT 'active'
       CHECK(state IN ('pending', 'active', 'left', 'removed')
             AND (role != 'teamlead' OR state = 'active'))""",
    """CREATE TABLE invitations (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        author_id TEXT NOT NULL REFERENCES users(id),
        role TEXT NOT NULL CHECK(role IN ('member', 'mentor')),
        token_hash TEXT NOT NULL UNIQUE,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL CHECK(expires_at > created_at),
        revoked_at INTEGER,
        max_uses INTEGER NOT NULL CHECK(max_uses > 0),
        uses INTEGER NOT NULL DEFAULT 0 CHECK(uses BETWEEN 0 AND max_uses)
    )""",
    "CREATE INDEX idx_invitations_project ON invitations(project_id, created_at)",
    """CREATE TABLE invitation_redemptions (
        invitation_id TEXT NOT NULL REFERENCES invitations(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES users(id),
        PRIMARY KEY(invitation_id, user_id)
    )""",
    """CREATE TABLE membership_events (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        actor_id TEXT NOT NULL REFERENCES users(id),
        occurred_at INTEGER NOT NULL,
        kind TEXT NOT NULL,
        details TEXT NOT NULL CHECK(json_valid(details))
    )""",
    "CREATE INDEX idx_membership_events_project ON membership_events(project_id, occurred_at)",
)


def live_project_sql(conn: Connection, project_column: str) -> str:
    """One project boundary for reads, listings, redemption and the recipient inbox."""
    if project_column not in {"p.id", "m.project_id", "n.project_id", "i.project_id"}:
        raise ValueError("Unknown project column")
    lead = f"""EXISTS (SELECT 1 FROM project_memberships lead
                  WHERE lead.project_id={project_column} AND lead.state='active'
                    AND lead.role='teamlead')"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 23:
        return lead
    unsealed = (
        f"NOT EXISTS (SELECT 1 FROM project_sealed_archives WHERE project_id={project_column})"
        if version >= 27
        else "1"
    )
    registered = (
        "NOT EXISTS (SELECT 1 FROM guest_identities WHERE user_id=g.owner_id)"
        if version >= 28
        else "1"
    )
    return f"""({unsealed} AND ({lead} OR EXISTS (
        SELECT 1 FROM project_governance g JOIN project_memberships owner
          ON owner.project_id=g.project_id AND owner.user_id=g.owner_id
        WHERE g.project_id={project_column} AND g.mode IN ('collective','delegated')
          AND owner.role='member' AND owner.state='active' AND {registered}
    )))"""


def live_project(conn: Connection, project: str) -> bool:
    return (
        conn.execute(
            f"SELECT 1 FROM projects p WHERE p.id=? AND {live_project_sql(conn, 'p.id')}",
            (project,),
        ).fetchone()
        is not None
    )


def active_role(conn: Connection, project_id: str, user_id: str) -> str | None:
    row = conn.execute(
        f"""SELECT role FROM project_memberships m
           WHERE project_id=? AND user_id=? AND state='active'
             AND {live_project_sql(conn, "m.project_id")}""",
        (project_id, user_id),
    ).fetchone()
    return row[0] if row else None


def record_event(conn: Connection, project: str, actor: str, kind: str, **details: object) -> None:
    conn.execute(
        """INSERT INTO membership_events (id, project_id, actor_id, occurred_at, kind, details)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            str(uuid4()),
            project,
            actor,
            int(time()),
            kind,
            json.dumps(details, ensure_ascii=False, allow_nan=False),
        ),
    )
