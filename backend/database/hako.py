"""SQLite v7 and revision metadata for Hako."""

from sqlite3 import Connection

QUEUE_TURNS_SCHEMA = """CREATE TABLE hako_queue_turns (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK(position>0)
)"""

ACTOR_TURNS_SCHEMA = """CREATE TABLE hako_actor_turns (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    actor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK(position>0),
    PRIMARY KEY(project_id, actor_id)
)"""

SCOPED_USAGE_SCHEMA = (
    "ALTER TABLE ai_usage ADD COLUMN charged_project_id TEXT",
    "ALTER TABLE ai_usage ADD COLUMN charged_actor_id TEXT",
    "ALTER TABLE ai_usage ADD COLUMN charged_defense INTEGER NOT NULL DEFAULT 0 "
    "CHECK(charged_defense IN (0,1))",
    """UPDATE ai_usage AS u SET
           charged_project_id=(SELECT j.project_id FROM ai_jobs j WHERE j.id=u.job_id),
           charged_actor_id=(SELECT j.actor_id FROM ai_jobs j WHERE j.id=u.job_id),
           charged_defense=coalesce((
               SELECT json_extract(j.input,'$.guide.purpose')='defense_review'
               FROM ai_jobs j WHERE j.id=u.job_id),0)""",
    """UPDATE ai_usage SET job_id=NULL,charged_actor_id=NULL
       WHERE charged_actor_id IN (SELECT id FROM users WHERE username LIKE '!deleted:%')""",
    "CREATE INDEX ai_usage_project_day ON ai_usage(charged_project_id,reserved_at)",
    "CREATE INDEX ai_usage_actor_day ON ai_usage(charged_actor_id,reserved_at)",
)


HAKO_SCHEMA = (
    """CREATE TABLE ai_jobs (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        actor_id TEXT NOT NULL REFERENCES users(id),
        case_version_id TEXT NOT NULL,
        operation TEXT NOT NULL CHECK(operation = 'case_analysis'),
        state TEXT NOT NULL
            CHECK(state IN ('queued','running','succeeded','failed','canceled','stale')),
        input TEXT NOT NULL CHECK(json_valid(input)),
        fingerprint TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL CHECK(max_attempts BETWEEN 1 AND 3),
        created_at REAL NOT NULL,
        started_at REAL,
        finished_at REAL,
        next_attempt_at REAL NOT NULL,
        lease_until REAL,
        attempt_token TEXT,
        repair_used INTEGER NOT NULL DEFAULT 0 CHECK(repair_used IN (0,1)),
        error_code TEXT,
        UNIQUE(id, project_id),
        FOREIGN KEY(case_version_id, project_id)
            REFERENCES case_versions(id, project_id) ON DELETE CASCADE
    )""",
    """CREATE UNIQUE INDEX idx_active_analysis ON ai_jobs(project_id, fingerprint)
       WHERE state IN ('queued','running')""",
    "CREATE INDEX idx_job_queue ON ai_jobs(state, next_attempt_at, created_at)",
    "CREATE INDEX idx_job_lease ON ai_jobs(state, lease_until)",
    "CREATE INDEX idx_job_project ON ai_jobs(project_id, case_version_id, created_at)",
    """CREATE TABLE ai_job_requests (
        project_id TEXT NOT NULL,
        key TEXT NOT NULL,
        case_version_id TEXT NOT NULL,
        request_force INTEGER NOT NULL CHECK(request_force IN (0,1)),
        job_id TEXT NOT NULL,
        PRIMARY KEY(project_id, key),
        FOREIGN KEY(job_id, project_id) REFERENCES ai_jobs(id, project_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE ai_proposals (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        job_id TEXT NOT NULL UNIQUE,
        validation_status TEXT NOT NULL CHECK(validation_status IN ('valid', 'invalid')),
        result TEXT CHECK(result IS NULL OR json_valid(result)),
        notices TEXT NOT NULL CHECK(json_valid(notices)),
        provenance TEXT NOT NULL CHECK(json_valid(provenance)),
        created_at REAL NOT NULL,
        review_status TEXT NOT NULL DEFAULT 'pending'
            CHECK(review_status IN ('pending','accepted','rejected')),
        review_key TEXT,
        review_input TEXT CHECK(review_input IS NULL OR json_valid(review_input)),
        reviewer_id TEXT REFERENCES users(id),
        reviewed_at REAL,
        applied_revision_id TEXT REFERENCES requirement_revisions(id) ON DELETE SET NULL,
        UNIQUE(project_id, review_key),
        FOREIGN KEY(job_id, project_id) REFERENCES ai_jobs(id, project_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX idx_proposal_project ON ai_proposals(project_id, created_at)",
    """CREATE TABLE ai_usage (
        id TEXT PRIMARY KEY NOT NULL,
        job_id TEXT REFERENCES ai_jobs(id) ON DELETE SET NULL,
        attempt_token TEXT NOT NULL,
        purpose TEXT NOT NULL CHECK(purpose IN ('generate','repair')),
        reserved_at REAL NOT NULL,
        completed_at REAL,
        outcome TEXT,
        prompt_tokens INTEGER,
        completion_tokens INTEGER,
        total_tokens INTEGER,
        UNIQUE(job_id, attempt_token, purpose)
    )""",
    "CREATE INDEX idx_ai_usage_day ON ai_usage(reserved_at)",
    "CREATE INDEX idx_ai_usage_job ON ai_usage(job_id, attempt_token)",
)

INSTRUCTION_VERSION = "case-analysis-1"
SCHEMA_VERSION = "case-analysis-1"


def daily_reserved_calls(conn: Connection, now: float, *, project_only: bool = False) -> int:
    day = int(now) // 86400 * 86400
    query = "SELECT count(*) FROM ai_usage WHERE reserved_at>=? AND outcome IS NOT 'not_sent'"
    if project_only:
        query += " AND conversation=0"
    return conn.execute(query, (day,)).fetchone()[0]


def authority_version(conn: Connection, project: str) -> str | None:
    row = conn.execute(
        """SELECT id FROM membership_events WHERE project_id=? AND kind='ownership_transferred'
           ORDER BY rowid DESC LIMIT 1""",
        (project,),
    ).fetchone()
    return row[0] if row else None


def context_versions(conn: Connection, project: str) -> dict | None:
    row = conn.execute(
        """SELECT id, version, json_extract(extraction, '$.status') FROM case_versions
           WHERE project_id=? ORDER BY version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    if row is None:
        return None
    revisions = dict(
        conn.execute(
            """SELECT kind, max(draft_version) FROM requirement_revisions
           WHERE project_id=? GROUP BY kind""",
            (project,),
        )
    )
    return {
        "case_version_id": row[0],
        "case_version": row[1],
        "extraction_status": row[2],
        "draft_version": revisions.get("draft", 0),
        "approved_version": revisions.get("approved", 0),
        "instruction_version": INSTRUCTION_VERSION,
        "schema_version": SCHEMA_VERSION,
        "authority_revision": authority_version(conn, project),
    }


def stale_jobs(conn: Connection, project: str, now: float, *, case_only: bool = False) -> None:
    conn.execute(
        """UPDATE ai_jobs SET state='stale', error_code='context_changed', finished_at=?,
           lease_until=NULL, attempt_token=NULL
           WHERE project_id=? AND state IN ('queued','running')
           AND operation<>'conversation' AND (?=0 OR operation='case_analysis')""",
        (now, project, case_only),
    )
