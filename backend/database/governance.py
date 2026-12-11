"""Project approval authority and the records needed to reproduce a collective decision."""

GOVERNANCE_SCHEMA = (
    """CREATE TABLE project_governance (
        project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL REFERENCES users(id),
        mode TEXT NOT NULL CHECK(mode IN ('solo','teamlead','collective','delegated')),
        version INTEGER NOT NULL CHECK(version>0)
    )""",
    """CREATE TABLE governance_proposals (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        author_id TEXT NOT NULL REFERENCES users(id),
        kind TEXT NOT NULL,
        payload TEXT NOT NULL CHECK(json_valid(payload)),
        basis TEXT NOT NULL CHECK(json_valid(basis)),
        status TEXT NOT NULL CHECK(status IN ('pending','accepted','rejected','stale','blocked')),
        version INTEGER NOT NULL DEFAULT 1,
        deadline INTEGER NOT NULL,
        collective INTEGER NOT NULL CHECK(collective IN (0,1)),
        result_ref TEXT,
        error_code TEXT,
        UNIQUE(id,project_id)
    )""",
    """CREATE INDEX governance_pending ON governance_proposals(project_id,deadline)
       WHERE status='pending'""",
    """CREATE TABLE governance_ballots (
        proposal_id TEXT NOT NULL REFERENCES governance_proposals(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        vote TEXT CHECK(vote IN ('yes','no','abstain')),
        PRIMARY KEY(proposal_id,member_id)
    )""",
    """CREATE TABLE governance_consents (
        proposal_id TEXT NOT NULL REFERENCES governance_proposals(id) ON DELETE CASCADE,
        member_id TEXT NOT NULL REFERENCES project_memberships(id) ON DELETE CASCADE,
        accepted_at INTEGER,
        PRIMARY KEY(proposal_id,member_id)
    )""",
    """CREATE TABLE governance_delegations (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        proposal_id TEXT NOT NULL UNIQUE,
        recipient_id TEXT NOT NULL,
        membership_epoch INTEGER NOT NULL,
        scope TEXT NOT NULL CHECK(scope IN ('coordinator','team_mentor')),
        actions TEXT NOT NULL CHECK(json_valid(actions)),
        reason TEXT NOT NULL,
        expires_at INTEGER NOT NULL,
        accepted_at INTEGER,
        revoked_at INTEGER,
        version INTEGER NOT NULL DEFAULT 1,
        FOREIGN KEY(proposal_id,project_id) REFERENCES governance_proposals(id,project_id)
            ON DELETE CASCADE,
        FOREIGN KEY(recipient_id,project_id) REFERENCES project_memberships(id,project_id)
            ON DELETE CASCADE
    )""",
    """CREATE INDEX governance_delegation_recipient
       ON governance_delegations(project_id,recipient_id,scope,expires_at)""",
    """CREATE TABLE governance_commands (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        actor_id TEXT NOT NULL REFERENCES users(id),
        request_key TEXT NOT NULL,
        digest TEXT NOT NULL,
        resource_id TEXT NOT NULL,
        PRIMARY KEY(project_id,actor_id,request_key)
    )""",
)


def installed(conn) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 23


def own_project(conn, project: str) -> bool:
    row = conn.execute(
        "SELECT json_extract(data,'$.project_kind') FROM projects WHERE id=?", (project,)
    ).fetchone()
    return row is not None and row[0] == "own"
