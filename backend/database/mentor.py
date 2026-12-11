"""Questions explicitly addressed to a human in the project."""

MENTOR_QUESTIONS_SCHEMA = (
    """CREATE TABLE mentor_questions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        asker_id TEXT NOT NULL,
        asker_epoch INTEGER NOT NULL,
        question_key TEXT NOT NULL,
        question_digest TEXT NOT NULL,
        task_id TEXT,
        text TEXT NOT NULL,
        sources TEXT NOT NULL CHECK(json_valid(sources)),
        audience TEXT NOT NULL CHECK(json_valid(audience)),
        answer TEXT,
        answer_key TEXT,
        answered_by TEXT,
        created_at INTEGER NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        UNIQUE(project_id,asker_id,asker_epoch,question_key),
        FOREIGN KEY(asker_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE
    )""",
    "CREATE INDEX mentor_questions_project ON mentor_questions(project_id,created_at)",
)
