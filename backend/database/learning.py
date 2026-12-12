"""Private, epoch-bound adaptation and voluntary practice. No task or result is created."""

LEARNING_SCHEMA = (
    "ALTER TABLE hako_tool_profiles RENAME TO hako_tool_profiles_v37",
    """CREATE TABLE hako_tool_profiles (
        member_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        membership_epoch INTEGER NOT NULL,
        tool_id TEXT NOT NULL,
        availability TEXT NOT NULL CHECK(availability IN (
            'available','unavailable','unknown','limited','exhausted'
        )),
        access TEXT NOT NULL CHECK(access IN ('free','paid','unknown','api','local','corporate')),
        version INTEGER NOT NULL CHECK(version>0),
        recorded_at INTEGER NOT NULL,
        PRIMARY KEY(member_id,membership_epoch,tool_id)
    )""",
    "INSERT INTO hako_tool_profiles SELECT * FROM hako_tool_profiles_v37",
    "DROP TABLE hako_tool_profiles_v37",
    """CREATE TABLE direction_profiles (
        member_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        membership_epoch INTEGER NOT NULL,
        direction TEXT NOT NULL,
        familiarity TEXT NOT NULL CHECK(familiarity IN ('unknown','new','some','familiar')),
        depth TEXT CHECK(depth IN ('hint','explain','practice')),
        version INTEGER NOT NULL CHECK(version>0),
        recorded_at INTEGER NOT NULL,
        PRIMARY KEY(member_id,membership_epoch,direction)
    )""",
    """CREATE TABLE practice_sessions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
        assignment_version INTEGER NOT NULL,
        question_id TEXT REFERENCES chat_mini_questions(question_id) ON DELETE SET NULL,
        direction TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN (
           'interest','specialist','deferred','coordination','permission','voting',
           'offered','started','completed','declined','stopped','return_to_work','stale'
        )),
        version INTEGER NOT NULL DEFAULT 1,
        specialist TEXT CHECK(specialist IS NULL OR json_valid(specialist)),
        specialist_reply TEXT,
        authority TEXT CHECK(authority IS NULL OR json_valid(authority)),
        proposal_id TEXT REFERENCES governance_proposals(id) ON DELETE SET NULL,
        reason TEXT,
        return_task_id TEXT,
        deferred_until INTEGER,
        created_at INTEGER NOT NULL,
        closed_at INTEGER,
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
    """CREATE UNIQUE INDEX one_active_practice ON practice_sessions(member_id,epoch)
        WHERE closed_at IS NULL""",
    "CREATE INDEX practice_project ON practice_sessions(project_id,closed_at)",
    """CREATE TABLE practice_actions (
        project_id TEXT NOT NULL,
        member_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        request_key TEXT NOT NULL,
        session_id TEXT NOT NULL REFERENCES practice_sessions(id) ON DELETE CASCADE,
        action TEXT NOT NULL,
        digest TEXT NOT NULL,
        at INTEGER NOT NULL,
        PRIMARY KEY(project_id,member_id,epoch,request_key),
        FOREIGN KEY(member_id,project_id) REFERENCES project_memberships(id,project_id)
    )""",
)
