"""Additive v15 schema for team and personal conversation storage."""

CHAT_SCHEMA = (
    """CREATE TABLE chat_threads (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('team','private')),
        owner_id TEXT,
        last_sequence INTEGER NOT NULL DEFAULT 0 CHECK(last_sequence>=0),
        CHECK((kind='private') = (owner_id IS NOT NULL)),
        UNIQUE(id,project_id),
        FOREIGN KEY(owner_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE UNIQUE INDEX chat_team_per_project ON chat_threads(project_id)
       WHERE kind='team'""",
    """CREATE UNIQUE INDEX chat_private_per_member ON chat_threads(project_id,owner_id)
       WHERE kind='private'""",
    """CREATE TABLE chat_messages (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        sequence INTEGER NOT NULL CHECK(sequence>0),
        author_kind TEXT NOT NULL CHECK(author_kind IN ('participant','hako')),
        author_id TEXT,
        created_at TEXT NOT NULL,
        body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 4000),
        task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
        reply_to TEXT,
        history_key TEXT NOT NULL UNIQUE,
        request_key TEXT,
        request_hash TEXT,
        CHECK((author_kind='participant') = (author_id IS NOT NULL)),
        CHECK((request_key IS NULL) = (request_hash IS NULL)),
        UNIQUE(thread_id,sequence),
        UNIQUE(thread_id,id),
        UNIQUE(thread_id,author_id,request_key),
        FOREIGN KEY(thread_id,project_id) REFERENCES chat_threads(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(author_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(thread_id,reply_to) REFERENCES chat_messages(thread_id,id)
    )""",
    """CREATE INDEX chat_message_rate ON chat_messages(thread_id,author_id,created_at)""",
    """CREATE INDEX chat_message_task_history ON chat_messages(thread_id,task_id,sequence)
       WHERE task_id IS NOT NULL""",
    """CREATE TABLE chat_admissions (
        membership_id TEXT PRIMARY KEY NOT NULL
            REFERENCES project_memberships(id) ON DELETE CASCADE,
        team_floor INTEGER NOT NULL CHECK(team_floor>=0),
        private_floor INTEGER NOT NULL CHECK(private_floor>=0)
    )""",
    """INSERT INTO chat_admissions(membership_id,team_floor,private_floor)
       SELECT id,0,0 FROM project_memberships
       WHERE state='active' AND role IN ('teamlead','member')""",
)


def _admission_trigger(name: str, action: str, guard: str = "") -> str:
    return f"""CREATE TRIGGER {name} AFTER {action} ON project_memberships
        WHEN NEW.state='active' AND NEW.role IN ('teamlead','member') {guard}
        BEGIN
            INSERT INTO chat_admissions(membership_id,team_floor,private_floor)
            VALUES (
                NEW.id,
                coalesce((SELECT last_sequence FROM chat_threads
                          WHERE project_id=NEW.project_id AND kind='team'),0),
                coalesce((SELECT last_sequence FROM chat_threads
                          WHERE project_id=NEW.project_id AND owner_id=NEW.id),0)
            )
            ON CONFLICT(membership_id) DO UPDATE SET
                team_floor=excluded.team_floor, private_floor=excluded.private_floor;
        END"""


CHAT_SCHEMA += (
    _admission_trigger("chat_admit_new_member", "INSERT"),
    _admission_trigger(
        "chat_readmit_member",
        "UPDATE OF state,role",
        "AND (OLD.state<>'active' OR OLD.role NOT IN ('teamlead','member'))",
    ),
)


def _task_link_trigger(name: str, action: str) -> str:
    return f"""CREATE TRIGGER {name} BEFORE {action} ON chat_messages
       WHEN NEW.task_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM tasks t JOIN chat_threads c ON c.project_id=t.project_id
           WHERE t.id=NEW.task_id AND t.project_id=NEW.project_id
           AND c.id=NEW.thread_id AND c.kind='private'
       )
       BEGIN SELECT RAISE(ABORT,'invalid chat task scope'); END"""


CHAT_SCHEMA += (
    _task_link_trigger("chat_task_insert", "INSERT"),
    _task_link_trigger("chat_task_update", "UPDATE OF task_id,thread_id,project_id"),
)
