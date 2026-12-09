"""SQLite v5 additions and revision helpers."""

from sqlite3 import Connection

LOBBY_SCHEMA = (
    "CREATE UNIQUE INDEX idx_tasks_id_project ON tasks(id, project_id)",
    "CREATE UNIQUE INDEX idx_memberships_id_project ON project_memberships(id, project_id)",
    """CREATE TABLE task_assignments (
        task_id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        membership_id TEXT,
        ended INTEGER NOT NULL DEFAULT 0 CHECK(ended IN (0, 1)),
        version INTEGER NOT NULL CHECK(version > 0),
        FOREIGN KEY(task_id, project_id) REFERENCES tasks(id, project_id) ON DELETE CASCADE,
        FOREIGN KEY(membership_id, project_id) REFERENCES project_memberships(id, project_id)
    )""",
    "CREATE INDEX idx_task_assignments_member ON task_assignments(membership_id, project_id)",
    "CREATE INDEX idx_task_assignments_project ON task_assignments(project_id)",
    """CREATE TABLE skill_profiles (
        membership_id TEXT PRIMARY KEY NOT NULL
            REFERENCES project_memberships(id) ON DELETE CASCADE,
        data TEXT NOT NULL CHECK(json_valid(data)),
        version INTEGER NOT NULL CHECK(version > 0)
    )""",
    """CREATE TABLE avatar_profiles (
        user_id TEXT PRIMARY KEY NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        data TEXT NOT NULL CHECK(json_valid(data)),
        version INTEGER NOT NULL CHECK(version > 0)
    )""",
    """CREATE TABLE lobby_revisions (
        project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL CHECK(revision > 0)
    )""",
    """CREATE INDEX idx_membership_events_kind ON membership_events(project_id, kind)""",
)


def lobby_revision(conn: Connection, project_id: str) -> int:
    row = conn.execute(
        "SELECT revision FROM lobby_revisions WHERE project_id = ?", (project_id,)
    ).fetchone()
    return row[0] if row else 0


def bump_lobby(conn: Connection, project_id: str) -> None:
    conn.execute(
        """INSERT INTO lobby_revisions VALUES (?, 1)
           ON CONFLICT(project_id) DO UPDATE SET revision = revision + 1""",
        (project_id,),
    )
