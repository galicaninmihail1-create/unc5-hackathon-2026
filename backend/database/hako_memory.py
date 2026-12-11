"""Append-only content revisions and idempotent decisions for private memory."""

from sqlite3 import Connection

SCHEMA = (
    """CREATE TABLE hako_memory_revisions (
        id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version >= 1),
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        source_version INTEGER NOT NULL CHECK(source_version >= 1),
        source_at TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 500),
        category TEXT NOT NULL CHECK(category IN ('skill_claim','preference','stable_constraint')),
        knowledge_kind TEXT NOT NULL CHECK(knowledge_kind IN ('claim','hypothesis','draft')),
        origin TEXT NOT NULL CHECK(origin IN ('dialogue_excerpt','owner_correction')),
        content_key TEXT NOT NULL,
        state TEXT NOT NULL
            CHECK(state IN ('pending','deferred','refused','consented','deleted','superseded')),
        state_version INTEGER NOT NULL DEFAULT 1 CHECK(state_version >= 1),
        decision_at TEXT,
        PRIMARY KEY(id, version, project_id, member_id),
        CHECK((state='pending') = (decision_at IS NULL)),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(thread_id,project_id) REFERENCES chat_threads(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(thread_id,source_id) REFERENCES chat_messages(thread_id,id) ON DELETE CASCADE
    )""",
    """CREATE UNIQUE INDEX hako_memory_head ON hako_memory_revisions(project_id,member_id,id)
       WHERE state<>'superseded'""",
    """CREATE INDEX hako_memory_content ON hako_memory_revisions
       (project_id,member_id,content_key)""",
    """CREATE INDEX hako_memory_source ON hako_memory_revisions(thread_id,source_id)""",
    """CREATE TABLE hako_memory_decisions (
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        request_key TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        memory_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        action TEXT NOT NULL
            CHECK(action IN ('accept','refuse','defer','correct','revoke','exclude')),
        decided_at TEXT NOT NULL,
        PRIMARY KEY(project_id,member_id,request_key),
        FOREIGN KEY(memory_id,version,project_id,member_id)
            REFERENCES hako_memory_revisions(id,version,project_id,member_id) ON DELETE CASCADE
    )""",
)


def migrate_memory(conn: Connection) -> None:
    for statement in SCHEMA:
        conn.execute(statement)
