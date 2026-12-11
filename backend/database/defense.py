"""Human practice and submission snapshots tied to current project sources."""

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
