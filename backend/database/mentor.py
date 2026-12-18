"""Questions explicitly addressed to a human in the project."""

from sqlite3 import Connection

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

# Shared working feedback is intentionally distinct from the private routed question.
MENTOR_FEEDBACK_SCHEMA = (
    """CREATE TABLE mentor_feedback (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('comment','recommendation','change_request')),
        subject TEXT NOT NULL
            CHECK(subject IN ('task','milestone','requirement','stage','project')),
        target TEXT NOT NULL,
        source TEXT NOT NULL CHECK(json_valid(source)),
        text TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        UNIQUE(project_id,member_id,epoch,request_key),
        UNIQUE(id,project_id),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX mentor_feedback_project ON mentor_feedback(project_id,subject,target)",
    """CREATE TABLE mentor_feedback_marks (
        feedback_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('considered','needs_decision')),
        version INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        PRIMARY KEY(feedback_id,version),
        UNIQUE(project_id,member_id,epoch,request_key),
        FOREIGN KEY(feedback_id,project_id) REFERENCES mentor_feedback(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
)

# New projections are independent of historical question rows and their exact byte contents.
MENTOR_SCOPE_SCHEMA = (
    """CREATE TABLE mentor_question_aliases (
        project_id TEXT NOT NULL,
        asker_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        question_id TEXT NOT NULL REFERENCES mentor_questions(id) ON DELETE CASCADE,
        PRIMARY KEY(project_id,asker_id,epoch,request_key)
    )""",
    """CREATE TABLE mentor_overviews (
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        scope_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        grant_id TEXT,
        basis TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision>0),
        reason TEXT NOT NULL,
        prepared_at INTEGER NOT NULL,
        job_id TEXT UNIQUE REFERENCES ai_jobs(id) ON DELETE SET NULL,
        advice TEXT,
        generated_at INTEGER,
        PRIMARY KEY(project_id,member_id,scope_id),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE
    )""",
)

# The v14 trigger used the entire membership epoch as an invalidation key.
# A review change must not revoke unrelated team, discussion or personal grants.
# rowid orders decisions in the same second. Never infer a renewed assignment
# from an old plan after a departure, even when upgrading pre-existing projects.
REVIEW_SCOPE_SCHEMA = (
    "DROP TRIGGER IF EXISTS sync_reviewer_update",
    """CREATE VIEW current_task_reviewers AS
       SELECT p.project_id, p.task_id, m.id AS member_id,
              coalesce(json_extract(h.details,'$.version'),0) AS revision
       FROM plan_tasks p JOIN tasks t ON t.id=p.task_id AND t.project_id=p.project_id
       JOIN project_memberships m ON m.project_id=p.project_id AND m.state='active'
         AND m.id=json_extract(t.data,'$.reviewer_membership_id')
       JOIN membership_events h ON h.rowid=(
          SELECT max(e.rowid) FROM membership_events e WHERE e.project_id=p.project_id
          AND ((e.kind='plan_approved' AND json_extract(e.details,'$.plan_id')=p.plan_id)
           OR (e.kind='plan_task_reviewer_changed'
               AND json_extract(e.details,'$.task_id')=p.task_id))
       )
       WHERE NOT EXISTS (
          SELECT 1 FROM membership_events d WHERE d.project_id=p.project_id
            AND d.kind IN ('membership_left','membership_removed') AND d.rowid>h.rowid
            AND json_extract(d.details,'$.member_id')=m.id
       )""",
)


def review_source(conn: Connection) -> str:
    """An SQL relation, also used during old-schema initialization before v45."""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= 45:
        return "current_task_reviewers"
    return """(SELECT project_id,id AS task_id,
              json_extract(data,'$.reviewer_membership_id') AS member_id,0 AS revision
              FROM tasks WHERE json_extract(data,'$.reviewer_membership_id') IS NOT NULL)"""
