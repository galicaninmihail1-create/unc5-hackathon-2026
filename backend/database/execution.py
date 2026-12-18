"""SQLite v10 adds task-owned blockers, command receipts and collaborators."""

PROBLEM_EPISODE_SCHEMA = (
    """CREATE TABLE problem_recurrences (
        episode_id TEXT PRIMARY KEY NOT NULL REFERENCES task_blockers(id) ON DELETE CASCADE,
        canonical_id TEXT NOT NULL REFERENCES task_blockers(id) ON DELETE CASCADE,
        previous_id TEXT NOT NULL UNIQUE REFERENCES task_blockers(id) ON DELETE CASCADE,
        CHECK(episode_id<>canonical_id AND episode_id<>previous_id)
    )""",
    "CREATE INDEX problem_recurrences_canonical ON problem_recurrences(canonical_id)",
)

PROBLEM_MERGE_SCHEMA = (
    """CREATE TABLE problem_merges (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        absorbed_id TEXT PRIMARY KEY NOT NULL REFERENCES task_blockers(id) ON DELETE CASCADE,
        canonical_id TEXT NOT NULL REFERENCES task_blockers(id) ON DELETE CASCADE,
        absorbed_episode_id TEXT NOT NULL UNIQUE REFERENCES task_blockers(id) ON DELETE CASCADE,
        retained_episode_id TEXT NOT NULL REFERENCES task_blockers(id) ON DELETE CASCADE,
        decision_id TEXT NOT NULL UNIQUE REFERENCES governance_proposals(id) ON DELETE CASCADE,
        CHECK(absorbed_id<>canonical_id AND absorbed_episode_id<>retained_episode_id)
    )""",
    "CREATE INDEX problem_merges_project ON problem_merges(project_id)",
    """CREATE VIEW problem_identity AS
       WITH RECURSIVE initial AS (
           SELECT b.project_id,b.id,coalesce(r.canonical_id,b.id) AS canonical_id
           FROM task_blockers b LEFT JOIN problem_recurrences r ON r.episode_id=b.id
       ), canonical(project_id,id,canonical_id) AS (
           SELECT project_id,id,canonical_id FROM initial
           UNION ALL
           SELECT c.project_id,c.id,m.canonical_id FROM canonical c
           JOIN problem_merges m ON m.project_id=c.project_id AND m.absorbed_id=c.canonical_id
       ), episodes(project_id,id,episode_id) AS (
           SELECT project_id,id,id FROM initial
           UNION ALL
           SELECT e.project_id,e.id,m.retained_episode_id FROM episodes e
           JOIN problem_merges m ON m.project_id=e.project_id AND m.absorbed_episode_id=e.episode_id
       )
       SELECT c.project_id,c.id,c.canonical_id,e.episode_id
       FROM canonical c JOIN episodes e ON e.id=c.id AND e.project_id=c.project_id
       WHERE NOT EXISTS (SELECT 1 FROM problem_merges m WHERE m.absorbed_id=c.canonical_id)
         AND NOT EXISTS (SELECT 1 FROM problem_merges m
                         WHERE m.absorbed_episode_id=e.episode_id)""",
)


def identity_table(conn, project):
    if (
        conn.execute("PRAGMA user_version").fetchone()[0] >= 35
        and conn.execute(
            "SELECT 1 FROM problem_merges WHERE project_id=? LIMIT 1", (project,)
        ).fetchone()
    ):
        return "problem_identity"
    return """(SELECT b.id,b.project_id,b.id AS episode_id,
                      coalesce(r.canonical_id,b.id) AS canonical_id
               FROM task_blockers b LEFT JOIN problem_recurrences r ON r.episode_id=b.id)"""


EXECUTION_SCHEMA = (
    """CREATE TABLE task_blockers (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('technical','coordination','external','other')),
        description TEXT NOT NULL,
        related_task_id TEXT CHECK(related_task_id<>task_id),
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        resolved_by TEXT REFERENCES users(id),
        resolved_at TEXT,
        resolution TEXT,
        CHECK((resolved_at IS NULL) = (resolved_by IS NULL)
            AND (resolved_at IS NULL) = (resolution IS NULL)),
        FOREIGN KEY(task_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id) ON DELETE CASCADE,
        FOREIGN KEY(related_task_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id)
    )""",
    "CREATE INDEX idx_task_blockers_lookup ON task_blockers(project_id,task_id,resolved_at)",
    """CREATE TABLE task_execution_requests (
        project_id TEXT NOT NULL,
        key TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        actor_id TEXT NOT NULL REFERENCES users(id),
        input TEXT NOT NULL CHECK(json_valid(input)),
        result TEXT NOT NULL CHECK(json_valid(result)),
        PRIMARY KEY(project_id,key),
        FOREIGN KEY(task_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE task_collaborators (
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        membership_id TEXT NOT NULL,
        ended_at TEXT,
        PRIMARY KEY(task_id,membership_id),
        FOREIGN KEY(task_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id) ON DELETE CASCADE,
        FOREIGN KEY(membership_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX idx_task_collaborators_project ON task_collaborators(project_id,task_id)",
    """CREATE INDEX idx_task_collaborators_membership
       ON task_collaborators(project_id,membership_id) WHERE ended_at IS NULL""",
)
