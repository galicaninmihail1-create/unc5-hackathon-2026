"""Additive storage for approved and historical technical resources."""

TECHNICAL_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS technical_revisions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        resource_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN (
            'workspace','component','artifact','contract','scenario','run','binding'
        )),
        version INTEGER NOT NULL CHECK(version > 0),
        state TEXT NOT NULL CHECK(state IN ('draft','approved','superseded')),
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        data TEXT NOT NULL CHECK(json_valid(data)),
        reason TEXT NOT NULL,
        approved_by TEXT REFERENCES users(id),
        approved_at TEXT,
        approval_reason TEXT,
        approval_input TEXT CHECK(approval_input IS NULL OR json_valid(approval_input)),
        UNIQUE(project_id,resource_id,version),
        UNIQUE(id,project_id)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_technical_current
       ON technical_revisions(project_id,resource_id) WHERE state='approved'""",
    """CREATE INDEX IF NOT EXISTS idx_technical_history
       ON technical_revisions(project_id,kind,resource_id,version DESC)""",
    """CREATE TABLE IF NOT EXISTS technical_requests (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        input TEXT NOT NULL CHECK(json_valid(input)),
        receipt TEXT NOT NULL CHECK(json_valid(receipt)),
        PRIMARY KEY(project_id,key)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_technical_bindings
       ON technical_revisions(project_id,json_extract(data,'$.result_id'))
       WHERE kind='binding'""",
)
