"""SQLite v6 for immutable source and requirement snapshots."""

CASE_SCHEMA = (
    """CREATE TABLE case_versions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        version INTEGER NOT NULL CHECK(version > 0),
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        source_type TEXT NOT NULL CHECK(source_type IN ('manual', 'pdf', 'docx', 'txt')),
        filename TEXT,
        sha256 TEXT NOT NULL,
        original BLOB NOT NULL,
        extraction TEXT NOT NULL CHECK(json_valid(extraction)),
        UNIQUE(project_id, version),
        UNIQUE(id, project_id)
    )""",
    """CREATE TABLE requirement_ids (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        author_id TEXT NOT NULL REFERENCES users(id)
    )""",
    "CREATE INDEX idx_requirement_ids_project ON requirement_ids(project_id)",
    """CREATE TABLE requirement_revisions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        case_version_id TEXT NOT NULL,
        draft_version INTEGER NOT NULL CHECK(draft_version > 0),
        kind TEXT NOT NULL CHECK(kind IN ('draft', 'approved')),
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        reason TEXT NOT NULL,
        items TEXT NOT NULL CHECK(json_valid(items)),
        idempotency_key TEXT,
        UNIQUE(project_id, kind, draft_version),
        UNIQUE(project_id, idempotency_key),
        FOREIGN KEY(case_version_id, project_id)
            REFERENCES case_versions(id, project_id) ON DELETE CASCADE
    )""",
)
