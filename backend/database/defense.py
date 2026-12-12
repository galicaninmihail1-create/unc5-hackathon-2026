"""Human practice and submission snapshots tied to current project sources."""

from sqlite3 import Connection

DEFENSE_SCHEMA = (
    """CREATE TABLE defense_records (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('practice','submission')),
        scope TEXT NOT NULL CHECK(scope IN ('private','team')),
        request_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        snapshot TEXT NOT NULL CHECK(json_valid(snapshot)),
        created_at INTEGER NOT NULL,
        UNIQUE(project_id,member_id,epoch,kind,request_key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX defense_records_project ON defense_records(project_id,kind,created_at)",
)


OUTCOME_SCHEMA = """CREATE TABLE project_outcomes (
    project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    id TEXT NOT NULL UNIQUE,
    actor_id TEXT NOT NULL REFERENCES users(id),
    completed_at INTEGER NOT NULL,
    snapshot TEXT NOT NULL CHECK(json_valid(snapshot))
)"""


def project_completed(conn: Connection, project: str) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 29 and (
        conn.execute("SELECT 1 FROM project_outcomes WHERE project_id=?", (project,)).fetchone()
        is not None
    )


PROJECT_ARCHIVE_SCHEMA = (
    "ALTER TABLE project_outcomes ADD COLUMN archived_at INTEGER",
    "ALTER TABLE project_outcomes ADD COLUMN archive_version INTEGER NOT NULL DEFAULT 0 "
    "CHECK(archive_version>=0)",
)


def project_archived(conn: Connection, project: str) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 34 and (
        conn.execute(
            "SELECT 1 FROM project_outcomes WHERE project_id=? AND archived_at IS NOT NULL",
            (project,),
        ).fetchone()
        is not None
    )
