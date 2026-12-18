"""Versioned authorization for external processing, separate from read permission."""

EXTERNAL_PROCESSING_SCHEMA = (
    """CREATE TABLE external_processing_consents (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        scope TEXT NOT NULL CHECK(scope IN ('personal','project','case_source')),
        subject_id TEXT NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        membership_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        epoch INTEGER NOT NULL,
        policy_version INTEGER NOT NULL,
        version INTEGER NOT NULL CHECK(version>0),
        allowed INTEGER NOT NULL CHECK(allowed IN (0,1)),
        evidence TEXT NOT NULL CHECK(json_valid(evidence)),
        recorded_at INTEGER NOT NULL,
        PRIMARY KEY(project_id,scope,subject_id)
    )""",
    """CREATE TABLE external_processing_requests (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        actor_id TEXT NOT NULL REFERENCES users(id),
        key TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY(project_id,actor_id,key)
    )""",
)


def migrate_dialogue_consents(conn) -> None:
    conn.execute(
        "ALTER TABLE external_processing_consents RENAME TO external_processing_consents_v31"
    )
    conn.execute(
        EXTERNAL_PROCESSING_SCHEMA[0].replace(
            "('personal','project','case_source')",
            "('personal','project','case_source','dialogue_personal','dialogue_project','message_source')",
        )
    )
    conn.execute(
        "INSERT INTO external_processing_consents SELECT * FROM external_processing_consents_v31"
    )
    conn.execute("DROP TABLE external_processing_consents_v31")


# v42. Extend the existing grant store, keeping legacy purposes separate.
# A receipt contains no text, model output, lease token or transport credentials.
EXTERNAL_RECEIPT_SCHEMA = (
    "ALTER TABLE ai_jobs ADD COLUMN external_seal TEXT",
    """CREATE TABLE external_processing_receipts (
        job_id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        policy_version INTEGER NOT NULL,
        evidence_hash TEXT NOT NULL,
        consent_refs TEXT NOT NULL CHECK(json_valid(consent_refs)
            AND json_type(consent_refs)='array'),
        audience_hash TEXT NOT NULL,
        valid_until INTEGER,
        invalidated_at INTEGER,
        FOREIGN KEY(job_id,project_id) REFERENCES ai_jobs(id,project_id) ON DELETE CASCADE
    )""",
    """CREATE INDEX external_receipts_live ON external_processing_receipts(project_id,valid_until)
       WHERE invalidated_at IS NULL""",
)


def migrate_projection_consents(conn) -> None:
    conn.execute(
        "ALTER TABLE external_processing_consents RENAME TO external_processing_consents_v41"
    )
    conn.execute(
        EXTERNAL_PROCESSING_SCHEMA[0].replace(
            "('personal','project','case_source')",
            "('personal','project','case_source','dialogue_personal','dialogue_project',"
            "'message_source','operation_project','operation_personal','projection_source')",
        )
    )
    conn.execute(
        "INSERT INTO external_processing_consents SELECT * FROM external_processing_consents_v41"
    )
    conn.execute("DROP TABLE external_processing_consents_v41")
    for statement in EXTERNAL_RECEIPT_SCHEMA:
        conn.execute(statement)
