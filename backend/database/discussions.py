"""Persistence for human-controlled project discussions."""

DISCUSSION_ANSWER_SCHEMA = (
    "ALTER TABLE discussion_messages ADD COLUMN is_hako INTEGER NOT NULL DEFAULT 0 "
    "CHECK(is_hako IN (0,1))",
    "ALTER TABLE discussion_proposals ADD COLUMN is_hako INTEGER NOT NULL DEFAULT 0 "
    "CHECK(is_hako IN (0,1))",
    """CREATE TABLE discussion_answer_jobs (
        job_id TEXT PRIMARY KEY NOT NULL REFERENCES ai_jobs(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL,
        thread_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        request_key TEXT NOT NULL,
        response_id TEXT UNIQUE,
        UNIQUE(thread_id,member_id,request_key),
        UNIQUE(thread_id,source_id),
        FOREIGN KEY(thread_id,project_id) REFERENCES discussions(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(thread_id,source_id) REFERENCES discussion_messages(discussion_id,id)
            ON DELETE CASCADE,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(thread_id,response_id) REFERENCES discussion_messages(discussion_id,id)
            ON DELETE CASCADE
    )""",
)

DISCUSSION_SCHEMA = (
    """CREATE TABLE discussions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        issue_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('active','archived','restricted')),
        roster_version INTEGER NOT NULL DEFAULT 1,
        last_sequence INTEGER NOT NULL DEFAULT 0,
        UNIQUE(id,project_id),
        UNIQUE(project_id,issue_id)
    )""",
    """CREATE TABLE discussion_periods (
        id TEXT PRIMARY KEY NOT NULL,
        discussion_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        membership_epoch INTEGER NOT NULL,
        floor INTEGER NOT NULL CHECK(floor>=0),
        ceiling INTEGER,
        ended_reason TEXT CHECK(ended_reason IN ('left','removed')),
        FOREIGN KEY(discussion_id,project_id) REFERENCES discussions(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id),
        CHECK(ceiling IS NULL OR ceiling>=floor)
    )""",
    """CREATE UNIQUE INDEX discussion_current_period ON discussion_periods(discussion_id,member_id)
       WHERE ended_reason IS NULL""",
    """CREATE INDEX discussion_member_period ON discussion_periods(project_id,member_id)
       WHERE ended_reason IS NULL""",
    """CREATE TABLE discussion_proposals (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        issue_id TEXT NOT NULL,
        discussion_id TEXT,
        kind TEXT NOT NULL CHECK(kind IN ('create','join','close','reopen')),
        state TEXT NOT NULL CHECK(state IN ('pending','accepted','canceled','expired','stale')),
        author_id TEXT NOT NULL,
        author_epoch INTEGER NOT NULL,
        scope_key TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        roster_version INTEGER,
        expires_at INTEGER NOT NULL,
        UNIQUE(id,project_id),
        FOREIGN KEY(discussion_id,project_id) REFERENCES discussions(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(author_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE UNIQUE INDEX discussion_pending ON discussion_proposals(project_id,kind,scope_key)
       WHERE state='pending'""",
    """CREATE TABLE discussion_ballots (
        proposal_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        membership_epoch INTEGER NOT NULL,
        decision TEXT CHECK(decision IN ('accept','refuse','defer','withdraw')),
        version INTEGER NOT NULL DEFAULT 0,
        invalidated INTEGER NOT NULL DEFAULT 0 CHECK(invalidated IN (0,1)),
        PRIMARY KEY(proposal_id,member_id),
        FOREIGN KEY(proposal_id,project_id) REFERENCES discussion_proposals(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE TABLE discussion_commands (
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        operation TEXT NOT NULL,
        key TEXT NOT NULL,
        digest TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        PRIMARY KEY(project_id,member_id,operation,key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE
    )""",
    """CREATE TABLE discussion_moderation (
        id TEXT PRIMARY KEY NOT NULL,
        discussion_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        target_id TEXT NOT NULL,
        author_id TEXT NOT NULL,
        reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 1000),
        occurred_at INTEGER NOT NULL,
        FOREIGN KEY(discussion_id,project_id) REFERENCES discussions(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(target_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(author_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE TABLE discussion_messages (
        id TEXT PRIMARY KEY NOT NULL,
        discussion_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        sequence INTEGER NOT NULL CHECK(sequence>0),
        author_id TEXT NOT NULL,
        body TEXT NOT NULL CHECK(length(trim(body)) BETWEEN 1 AND 4000),
        reply_to TEXT,
        created_at INTEGER NOT NULL,
        UNIQUE(discussion_id,id),
        UNIQUE(discussion_id,sequence),
        FOREIGN KEY(discussion_id,project_id) REFERENCES discussions(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(author_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(discussion_id,reply_to) REFERENCES discussion_messages(discussion_id,id)
    )""",
    """CREATE TABLE discussion_excerpt_grants (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        discussion_id TEXT NOT NULL,
        author_id TEXT NOT NULL,
        author_epoch INTEGER NOT NULL,
        author_period_id TEXT NOT NULL REFERENCES discussion_periods(id) ON DELETE CASCADE,
        source_thread_id TEXT NOT NULL,
        source_id TEXT NOT NULL,
        source_digest TEXT NOT NULL,
        start_offset INTEGER NOT NULL CHECK(start_offset>=0),
        end_offset INTEGER NOT NULL CHECK(end_offset>start_offset),
        purpose TEXT NOT NULL CHECK(purpose IN ('display','summary')),
        created_at INTEGER NOT NULL,
        version INTEGER NOT NULL DEFAULT 1,
        revoked_at INTEGER,
        FOREIGN KEY(discussion_id,project_id) REFERENCES discussions(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(author_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(source_thread_id,project_id) REFERENCES chat_threads(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(source_thread_id,source_id) REFERENCES chat_messages(thread_id,id)
            ON DELETE CASCADE
    )""",
    """CREATE TABLE discussion_excerpt_recipients (
        grant_id TEXT NOT NULL REFERENCES discussion_excerpt_grants(id) ON DELETE CASCADE,
        period_id TEXT NOT NULL REFERENCES discussion_periods(id) ON DELETE CASCADE,
        PRIMARY KEY(grant_id,period_id)
    )""",
    """CREATE TABLE discussion_results (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        discussion_id TEXT NOT NULL,
        author_id TEXT NOT NULL,
        body TEXT NOT NULL CHECK(length(trim(body)) BETWEEN 1 AND 4000),
        supersedes TEXT UNIQUE,
        created_at INTEGER NOT NULL,
        UNIQUE(discussion_id,id),
        FOREIGN KEY(discussion_id,project_id) REFERENCES discussions(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(author_id,project_id) REFERENCES project_memberships(id,project_id),
        FOREIGN KEY(discussion_id,supersedes) REFERENCES discussion_results(discussion_id,id)
    )""",
    """CREATE TABLE discussion_result_sources (
        result_id TEXT NOT NULL REFERENCES discussion_results(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('message','excerpt')),
        source_id TEXT NOT NULL,
        digest TEXT NOT NULL,
        PRIMARY KEY(result_id,kind,source_id)
    )""",
    """CREATE TABLE discussion_result_audience (
        result_id TEXT NOT NULL REFERENCES discussion_results(id) ON DELETE CASCADE,
        period_id TEXT NOT NULL REFERENCES discussion_periods(id) ON DELETE CASCADE,
        PRIMARY KEY(result_id,period_id)
    )""",
)


# v41. Existing votes stay in place, but old incomplete invitations have no
# recorded working version against which the second acceptance can be checked.
DISCUSSION_SAFETY_SCHEMA = (
    """CREATE TABLE discussion_admission_bases (
        proposal_id TEXT PRIMARY KEY NOT NULL REFERENCES discussion_proposals(id) ON DELETE CASCADE,
        digest TEXT NOT NULL CHECK(length(digest)=64)
    )""",
    """CREATE TABLE discussion_review_actions (
        dispute_id TEXT NOT NULL REFERENCES discussion_moderation(id) ON DELETE CASCADE,
        version INTEGER NOT NULL CHECK(version>0),
        action TEXT NOT NULL,
        occurred_at INTEGER NOT NULL,
        PRIMARY KEY(dispute_id,version)
    )""",
    """UPDATE discussion_proposals SET state='stale', version=version+1
        WHERE state='pending' AND kind IN ('create','reopen')""",
)
