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
