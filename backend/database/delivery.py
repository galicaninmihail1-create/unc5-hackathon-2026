"""Short-lived fingerprints for selective invalidation. No package contents or prompts."""

DELIVERY_SCHEMA = (
    """CREATE TABLE package_receipts (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        role TEXT NOT NULL,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        tool TEXT,
        handoff TEXT CHECK(handoff IS NULL OR json_valid(handoff)),
        request_digest TEXT NOT NULL,
        expires_at INTEGER NOT NULL,
        basis TEXT NOT NULL,
        section_hashes TEXT NOT NULL CHECK(json_valid(section_hashes)),
        previous_id TEXT REFERENCES package_receipts(id) ON DELETE CASCADE,
        stale_at INTEGER,
        revoked_at INTEGER,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX package_project ON package_receipts(project_id,expires_at)",
    "CREATE INDEX package_previous ON package_receipts(previous_id)",
    """CREATE TABLE presentation_choice (
        member_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        epoch INTEGER NOT NULL,
        willing INTEGER NOT NULL CHECK(willing IN (0,1)),
        version INTEGER NOT NULL,
        recorded_at INTEGER NOT NULL,
        PRIMARY KEY(member_id,epoch)
    )""",
)
