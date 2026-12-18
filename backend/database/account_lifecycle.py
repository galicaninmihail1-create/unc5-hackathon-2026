"""Non-content deletion receipts and protected project archives."""

ACCOUNT_LIFECYCLE_SCHEMA = (
    """CREATE TABLE account_tombstones (
        user_id TEXT PRIMARY KEY NOT NULL,
        deleted_at INTEGER NOT NULL CHECK(deleted_at>0)
    )""",
    """CREATE TABLE project_sealed_archives (
        project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        sealed_at INTEGER NOT NULL CHECK(sealed_at>0)
    )""",
    """CREATE TRIGGER protected_archive_no_new_lead BEFORE INSERT ON project_memberships
       WHEN NEW.role='teamlead' AND NEW.state='active' AND EXISTS(
           SELECT 1 FROM project_sealed_archives WHERE project_id=NEW.project_id)
       BEGIN SELECT RAISE(ABORT,'protected project archive'); END""",
    """CREATE TRIGGER protected_archive_no_lead_change
       BEFORE UPDATE OF role,state,project_id ON project_memberships
       WHEN NEW.role='teamlead' AND NEW.state='active' AND EXISTS(
           SELECT 1 FROM project_sealed_archives WHERE project_id=NEW.project_id)
       BEGIN SELECT RAISE(ABORT,'protected project archive'); END""",
)


# v43. Content-free proofs are part of durable chat authorization. Do not copy
# prompts, message bodies, authentication tokens or user names into the ledger.
RETENTION_SCHEMA = (
    """CREATE TABLE retained_history_proofs (
        job_id TEXT PRIMARY KEY NOT NULL REFERENCES ai_jobs(id) ON DELETE CASCADE,
        origin_hash TEXT NOT NULL CHECK(length(origin_hash)=64),
        receipt_hash TEXT CHECK(receipt_hash IS NULL OR length(receipt_hash)=64)
    )""",
    """CREATE TABLE privacy_revocations (
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version>=0),
        withdrawn_at INTEGER NOT NULL CHECK(withdrawn_at>0),
        request_digest TEXT UNIQUE,
        PRIMARY KEY(kind,target,version)
    )""",
    "CREATE INDEX privacy_withdrawn ON privacy_revocations(withdrawn_at)",
    """CREATE TABLE security_audit (
        id INTEGER PRIMARY KEY,
        event TEXT NOT NULL,
        occurred_at INTEGER NOT NULL
    )""",
    "CREATE INDEX security_audit_time ON security_audit(occurred_at)",
    """CREATE TRIGGER privacy_project_delete AFTER DELETE ON projects
        BEGIN INSERT INTO privacy_revocations(kind,target,version,withdrawn_at)
        VALUES ('project',OLD.id,1,unixepoch()) ON CONFLICT DO NOTHING; END""",
    *(
        f"""CREATE TRIGGER privacy_audit_{event} AFTER {change}
            BEGIN INSERT INTO security_audit(event,occurred_at)
            VALUES ('{event}',unixepoch()); END"""
        for event, change in (
            ("session_created", "INSERT ON sessions"),
            ("session_closed", "DELETE ON sessions"),
            ("account_removed", "INSERT ON account_tombstones"),
            (
                "access_changed",
                "UPDATE OF role,state ON project_memberships "
                "WHEN OLD.role IS NOT NEW.role OR OLD.state IS NOT NEW.state",
            ),
            ("permission_created", "INSERT ON external_processing_consents"),
            ("permission_changed", "UPDATE ON external_processing_consents"),
            ("withdrawal", "INSERT ON privacy_revocations"),
            ("export_issued", "INSERT ON personal_data_exports"),
            (
                "export_revoked",
                "UPDATE OF revoked_at ON personal_data_exports "
                "WHEN OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL",
            ),
        )
    ),
)
