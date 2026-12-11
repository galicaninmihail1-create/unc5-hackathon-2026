"""Additive dialogue link and extension of the existing job operation constraint."""

from sqlite3 import Connection

from backend.database.launch import OPERATIONS, _rebuild_hako
from backend.database.sync import MARKERS
from backend.database.verification import VERIFICATION_SCHEMA

DIALOGUE_SCHEMA = """CREATE TABLE chat_answer_jobs (
    job_id TEXT PRIMARY KEY NOT NULL,
    project_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    response_id TEXT UNIQUE,
    UNIQUE(thread_id,source_id),
    UNIQUE(thread_id,member_id,request_key),
    FOREIGN KEY(job_id,project_id) REFERENCES ai_jobs(id,project_id) ON DELETE CASCADE,
    FOREIGN KEY(thread_id,project_id) REFERENCES chat_threads(id,project_id) ON DELETE CASCADE,
    FOREIGN KEY(thread_id,source_id) REFERENCES chat_messages(thread_id,id) ON DELETE CASCADE,
    FOREIGN KEY(thread_id,response_id) REFERENCES chat_messages(thread_id,id) ON DELETE CASCADE,
    FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
)"""

TEAM_ANSWER_BASIS_SCHEMA = """CREATE TABLE chat_team_answer_basis (
    thread_id TEXT NOT NULL,
    response_id TEXT NOT NULL,
    first_sequence INTEGER NOT NULL CHECK(first_sequence > 0),
    source_ids TEXT NOT NULL CHECK(json_valid(source_ids) AND json_type(source_ids)='array'),
    PRIMARY KEY(thread_id,response_id),
    FOREIGN KEY(thread_id,response_id) REFERENCES chat_messages(thread_id,id) ON DELETE CASCADE
)"""

_TRIGGER_NAMES = ("job_insert", "job_update", "proposal_insert", "proposal_update")


def migrate_dialogue(conn: Connection) -> None:
    for name in _TRIGGER_NAMES:
        conn.execute(f"DROP TRIGGER sync_{name}")
    conn.execute("DROP INDEX idx_critical_jobs_result")
    conn.execute("ALTER TABLE critical_review_requests RENAME TO critical_review_requests_v15")
    _rebuild_hako(
        conn,
        15,
        (*OPERATIONS, "plan_generation", "result_review", "conversation"),
        applied_plan=True,
        conversation=True,
    )
    conn.execute(next(ddl for ddl in VERIFICATION_SCHEMA if "idx_critical_jobs_result" in ddl))
    conn.execute(
        "ALTER TABLE ai_usage ADD COLUMN conversation INTEGER NOT NULL DEFAULT 0 "
        "CHECK(conversation IN (0,1))"
    )
    conn.execute(DIALOGUE_SCHEMA)
    for ddl in MARKERS:
        if ddl.split()[2] in {f"sync_{name}" for name in _TRIGGER_NAMES}:
            conn.execute(ddl)
