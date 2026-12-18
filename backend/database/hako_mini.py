"""Private initiative state attached to messages in the existing personal thread."""

MINI_SCHEMA = (
    """CREATE TABLE chat_mini_questions (
        question_id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        membership_epoch INTEGER NOT NULL,
        task_id TEXT NOT NULL,
        source_version INTEGER NOT NULL,
        scenario TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','snoozed','answered','refused','canceled')),
        version INTEGER NOT NULL DEFAULT 1 CHECK(version > 0),
        read_at TEXT,
        snooze_until TEXT,
        answer_id TEXT,
        CHECK((state='answered') = (answer_id IS NOT NULL)),
        CHECK((state='snoozed') = (snooze_until IS NOT NULL)),
        UNIQUE(member_id,membership_epoch,task_id,source_version,scenario),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(thread_id,project_id) REFERENCES chat_threads(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(thread_id,question_id) REFERENCES chat_messages(thread_id,id) ON DELETE CASCADE,
        FOREIGN KEY(thread_id,answer_id) REFERENCES chat_messages(thread_id,id) ON DELETE CASCADE
    )""",
    """CREATE TABLE chat_mini_actions (
        question_id TEXT NOT NULL REFERENCES chat_mini_questions(question_id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY(question_id,key)
    )""",
)
