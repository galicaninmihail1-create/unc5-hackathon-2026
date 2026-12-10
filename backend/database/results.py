"""Additive storage for immutable reports, evidence and human decisions."""

RESULT_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS task_result_revisions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version > 0),
        author_id TEXT NOT NULL REFERENCES users(id),
        author_membership_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        report TEXT NOT NULL CHECK(json_valid(report)),
        basis TEXT NOT NULL CHECK(json_valid(basis)),
        draft_context TEXT NOT NULL,
        submitted_at TEXT,
        submitted_context TEXT,
        completed_at TEXT,
        closed_at TEXT,
        UNIQUE(task_id,version),
        UNIQUE(id,project_id),
        FOREIGN KEY(task_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id) ON DELETE CASCADE,
        FOREIGN KEY(author_membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_result_project "
    "ON task_result_revisions(project_id,task_id,version)",
    """CREATE TABLE IF NOT EXISTS task_result_evidence (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        criterion_id TEXT NOT NULL,
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        material TEXT NOT NULL CHECK(json_valid(material)),
        content BLOB,
        FOREIGN KEY(revision_id,project_id)
            REFERENCES task_result_revisions(id,project_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX IF NOT EXISTS idx_evidence_revision ON task_result_evidence(revision_id)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_project ON task_result_evidence(project_id)",
    """CREATE TABLE IF NOT EXISTS task_criterion_reviews (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        criterion_id TEXT NOT NULL,
        reviewer_id TEXT NOT NULL REFERENCES users(id),
        reviewer_membership_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        decision TEXT NOT NULL CHECK(json_valid(decision)),
        context TEXT NOT NULL,
        FOREIGN KEY(revision_id,project_id)
            REFERENCES task_result_revisions(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(reviewer_membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_reviews_revision ON task_criterion_reviews(revision_id)",
)
