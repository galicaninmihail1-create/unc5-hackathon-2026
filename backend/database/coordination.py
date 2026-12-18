"""Persist factual work assistance and revisions over the immutable approved plan."""

COORDINATION_SCHEMA = (
    """CREATE TABLE work_support (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        blocker_id TEXT NOT NULL REFERENCES task_blockers(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        assignment_version INTEGER NOT NULL,
        started_at INTEGER NOT NULL,
        circumstance TEXT NOT NULL,
        question_id TEXT REFERENCES chat_mini_questions(question_id) ON DELETE SET NULL,
        version INTEGER NOT NULL DEFAULT 1,
        closed_at INTEGER,
        contact TEXT CHECK(contact IS NULL OR json_valid(contact)),
        contact_state TEXT CHECK(contact_state IN (
            'requested','deferred','accepted','declined','answered','expired','withdrawn','stale'
        )),
        contact_until INTEGER,
        deferred_until INTEGER,
        advice TEXT,
        failed_at INTEGER,
        escalation TEXT CHECK(escalation IS NULL OR escalation IN ('consented','blocked')),
        audience TEXT CHECK(audience IS NULL OR json_valid(audience)),
        dismissed INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE UNIQUE INDEX work_support_open ON work_support(blocker_id) WHERE closed_at IS NULL",
    "CREATE INDEX work_support_project ON work_support(project_id,closed_at)",
    """CREATE TABLE support_actions (
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        support_id TEXT NOT NULL REFERENCES work_support(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        digest TEXT NOT NULL,
        at INTEGER NOT NULL,
        PRIMARY KEY(project_id,member_id,epoch,request_key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE TABLE addressed_access (
        event_id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        channel TEXT NOT NULL,
        member_id TEXT NOT NULL,
        required_role TEXT NOT NULL,
        grant_id TEXT,
        until_at INTEGER,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    "CREATE INDEX addressed_project ON addressed_access(project_id,channel)",
    """CREATE TABLE work_review_schedule (
        project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        basis TEXT NOT NULL,
        reviewed_at INTEGER NOT NULL
    )""",
    """CREATE TABLE route_revisions (
        decision_id TEXT PRIMARY KEY NOT NULL REFERENCES governance_proposals(id) ON DELETE CASCADE,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        plan_id TEXT NOT NULL,
        revision INTEGER NOT NULL,
        data TEXT NOT NULL CHECK(json_valid(data)),
        created_at INTEGER NOT NULL,
        UNIQUE(project_id,revision),
        FOREIGN KEY(plan_id,project_id) REFERENCES plan_versions(id,project_id) ON DELETE CASCADE
    )""",
)
