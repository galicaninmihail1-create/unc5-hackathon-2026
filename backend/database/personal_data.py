"""Short-lived receipts for private profile export and explicit selective transfer."""

PERSONAL_DATA_SCHEMA = (
    """CREATE TABLE personal_data_exports (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        format TEXT NOT NULL CHECK(format IN ('json','markdown')),
        data_digest TEXT NOT NULL,
        expires_at INTEGER NOT NULL,
        revoked_at INTEGER,
        UNIQUE(project_id,member_id,epoch,request_key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE
    )""",
    """CREATE TABLE personal_data_transfers (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        resulting_version INTEGER NOT NULL,
        PRIMARY KEY(project_id,member_id,epoch,request_key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE
    )""",
)
