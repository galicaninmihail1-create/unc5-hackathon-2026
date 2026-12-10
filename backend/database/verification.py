"""Additive storage for explicit verification decisions."""

VERIFICATION_SCHEMA = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_requirement_ids_scope ON requirement_ids(id,project_id)",
    """CREATE TABLE IF NOT EXISTS requirement_confirmations (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        requirement_id TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version > 0),
        actor_id TEXT NOT NULL REFERENCES users(id),
        membership_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        basis TEXT NOT NULL CHECK(json_valid(basis)),
        input TEXT NOT NULL CHECK(json_valid(input)),
        request_key TEXT NOT NULL,
        UNIQUE(project_id, request_key),
        UNIQUE(project_id,requirement_id,version),
        FOREIGN KEY(revision_id,project_id) REFERENCES requirement_revisions(id,project_id),
        FOREIGN KEY(requirement_id,project_id) REFERENCES requirement_ids(id,project_id),
        FOREIGN KEY(membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_requirement_confirmation_history
       ON requirement_confirmations(project_id,requirement_id)""",
    """CREATE TABLE IF NOT EXISTS critical_review_requests (
        project_id TEXT NOT NULL,
        request_key TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        expected_version INTEGER NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        job_id TEXT NOT NULL,
        PRIMARY KEY(project_id,request_key),
        FOREIGN KEY(revision_id,project_id)
            REFERENCES task_result_revisions(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(job_id,project_id) REFERENCES ai_jobs(id,project_id) ON DELETE CASCADE
    )""",
    """CREATE INDEX IF NOT EXISTS idx_critical_jobs_result
       ON ai_jobs(project_id, json_extract(input,'$.result_id')) WHERE operation='result_review'""",
    """CREATE TABLE IF NOT EXISTS critical_review_decisions (
        id TEXT PRIMARY KEY NOT NULL,
        revision_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        membership_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(json_valid(decision)),
        FOREIGN KEY(revision_id,project_id)
            REFERENCES task_result_revisions(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_critical_review_revision
       ON critical_review_decisions(project_id,revision_id)""",
    """CREATE TABLE IF NOT EXISTS milestone_confirmations (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        milestone_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version > 0),
        actor_id TEXT NOT NULL REFERENCES users(id),
        membership_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        basis TEXT NOT NULL CHECK(json_valid(basis)),
        input TEXT NOT NULL CHECK(json_valid(input)),
        request_key TEXT NOT NULL,
        UNIQUE(project_id,request_key),
        UNIQUE(milestone_id,version),
        FOREIGN KEY(milestone_id,project_id,plan_id)
            REFERENCES plan_milestones(id,project_id,plan_id) ON DELETE CASCADE,
        FOREIGN KEY(membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
)
