"""Private, task-bound records of diagnostic attempts."""

DIAGNOSTIC_SCHEMA = (
    """CREATE TABLE hako_diagnostic_attempts (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        membership_epoch INTEGER NOT NULL,
        task_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        command_digest TEXT NOT NULL,
        hypothesis TEXT NOT NULL CHECK(length(trim(hypothesis)) BETWEEN 1 AND 500),
        attempted_check TEXT NOT NULL CHECK(length(trim(attempted_check)) BETWEEN 1 AND 500),
        outcome TEXT NOT NULL CHECK(outcome IN
            ('inconclusive','reproduced','not_reproduced','reported_resolved')),
        created_at TEXT NOT NULL,
        UNIQUE(project_id,member_id,membership_epoch,idempotency_key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(task_id,project_id,plan_id) REFERENCES plan_tasks(task_id,project_id,plan_id)
            ON DELETE CASCADE
    )""",
    """CREATE INDEX hako_diagnostic_owner_task
       ON hako_diagnostic_attempts(project_id,member_id,membership_epoch,task_id,plan_id)""",
)
