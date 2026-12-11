"""SQLite v8 launch snapshots and context version selection."""

import hashlib
import json
from sqlite3 import Connection

from backend.database.hako import HAKO_SCHEMA, authority_version, context_versions
from backend.database.lobby import lobby_revision

SKILL_FIELDS = (
    "programming_languages",
    "development_tools",
    "design_tools",
    "analytical_skills",
    "research_skills",
    "presentation_skills",
    "organizational_skills",
)
PROFILE_FIELDS = frozenset(SKILL_FIELDS) | {
    "hackathon_experience",
    "technical_level",
    "ai_experience",
    "preferred_directions",
    "learning_goals",
    "availability",
}


def participants(conn: Connection, project: str) -> dict[str, dict]:
    return {
        member: {k: v for k, v in json.loads(data or "{}").items() if k in PROFILE_FIELDS}
        for member, data in conn.execute(
            """SELECT m.id,s.data FROM project_memberships m
               LEFT JOIN skill_profiles s ON s.membership_id=m.id
               WHERE m.project_id=? AND m.state='active' AND m.role IN ('teamlead','member')
               ORDER BY m.id""",
            (project,),
        )
    }


OPERATIONS = ("case_analysis", "role_suggestion", "concept_generation", "role_refinement")
OP_KIND = {"role_suggestion": "roles", "concept_generation": "concepts", "role_refinement": "roles"}
LAUNCH_SCHEMA = (
    "CREATE UNIQUE INDEX idx_requirements_id_project ON requirement_revisions(id, project_id)",
    """CREATE TABLE launch_versions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('roles','concepts','passport')),
        version INTEGER NOT NULL CHECK(version > 0),
        state TEXT NOT NULL CHECK(state IN ('draft','approved')),
        phase TEXT CHECK(phase IN ('preliminary','refined')),
        case_version_id TEXT NOT NULL,
        requirements_id TEXT NOT NULL,
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        reason TEXT NOT NULL,
        basis TEXT NOT NULL CHECK(json_valid(basis)),
        data TEXT NOT NULL CHECK(json_valid(data)),
        UNIQUE(project_id,kind,version),
        UNIQUE(id,project_id),
        FOREIGN KEY(case_version_id,project_id) REFERENCES case_versions(id,project_id),
        FOREIGN KEY(requirements_id,project_id) REFERENCES requirement_revisions(id,project_id)
    )""",
    """CREATE INDEX idx_launch_approved ON launch_versions(project_id,kind,state,phase,version)""",
    """CREATE TABLE launch_requests (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        payload TEXT NOT NULL,
        result TEXT NOT NULL CHECK(json_valid(result)),
        PRIMARY KEY(project_id,key)
    )""",
    """CREATE INDEX idx_feedback_revision ON membership_events(
       project_id, kind, json_extract(details,'$.revision_id'))""",
)
HAKO_TABLES = ("ai_jobs", "ai_job_requests", "ai_proposals", "ai_usage")


def _rebuild_hako(
    conn: Connection,
    previous: int,
    operations: tuple[str, ...],
    applied_plan: bool = False,
    *,
    conversation: bool = False,
) -> None:
    suffix = f"_v{previous}"
    for table in HAKO_TABLES:
        conn.execute(f"ALTER TABLE {table} RENAME TO {table}{suffix}")
    for ddl in HAKO_SCHEMA:
        if ddl.startswith(("CREATE INDEX", "CREATE UNIQUE INDEX")):
            conn.execute(f"DROP INDEX {ddl.split('INDEX ', 1)[1].split()[0]}")
        ddl = ddl.replace("operation = 'case_analysis'", f"operation IN {operations!r}")
        if conversation and ddl.startswith("CREATE TABLE ai_jobs"):
            ddl = ddl.replace("case_version_id TEXT NOT NULL", "case_version_id TEXT")
            ddl = ddl.replace(
                "UNIQUE(id, project_id),",
                "CHECK((operation='conversation') = (case_version_id IS NULL)), "
                "UNIQUE(id, project_id),",
            )
        conn.execute(ddl)
    conn.execute(
        "ALTER TABLE ai_proposals ADD COLUMN applied_launch_id TEXT "
        "REFERENCES launch_versions(id) ON DELETE SET NULL"
    )
    if applied_plan:
        conn.execute(
            "ALTER TABLE ai_proposals ADD COLUMN applied_plan_id TEXT "
            "REFERENCES plan_versions(id) ON DELETE SET NULL"
        )
    for table in HAKO_TABLES:
        columns = ", ".join(
            column[1] for column in conn.execute(f"PRAGMA table_info({table}{suffix})")
        )
        conn.execute(
            f"INSERT INTO {table} (rowid,{columns}) SELECT rowid,{columns} FROM {table}{suffix}"
        )
    if conversation:
        request_ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='critical_review_requests_v15'"
        ).fetchone()[0]
        conn.execute(
            request_ddl.replace(
                '"critical_review_requests_v15"', "critical_review_requests"
            ).replace('"ai_jobs_v15"', "ai_jobs")
        )
        conn.execute(
            "INSERT INTO critical_review_requests SELECT * FROM critical_review_requests_v15"
        )
        conn.execute("DROP TABLE critical_review_requests_v15")
    for table in reversed(HAKO_TABLES):
        conn.execute(f"DROP TABLE {table}{suffix}")


def migrate_hako(conn: Connection) -> None:
    _rebuild_hako(conn, 7, OPERATIONS)


def migrate_planning_jobs(conn: Connection) -> None:
    _rebuild_hako(conn, 8, (*OPERATIONS, "plan_generation"), applied_plan=True)


def latest(
    conn: Connection,
    project: str,
    kind: str,
    *,
    state: str | None = None,
    phase: str | None = None,
    version: int | None = None,
) -> dict | None:
    cursor = conn.execute(
        """SELECT * FROM launch_versions WHERE project_id=? AND kind=?
           AND (? IS NULL OR state=?) AND (? IS NULL OR phase=?) AND (? IS NULL OR version=?)
           ORDER BY version DESC LIMIT 1""",
        (project, kind, state, state, phase, phase, version, version),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    data = dict(zip((column[0] for column in cursor.description), row, strict=True))
    data["basis"] = json.loads(data["basis"])
    data["data"] = json.loads(data["data"])
    return data


def candidate_case_id(conn: Connection, project: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM case_versions WHERE project_id=? ORDER BY version DESC LIMIT 1", (project,)
    ).fetchone()
    return row[0] if row else None


def effective_case_id(conn: Connection, project: str) -> str | None:
    row = conn.execute(
        """SELECT case_version_id FROM requirement_revisions WHERE project_id=? AND kind='approved'
           ORDER BY draft_version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    return row[0] if row else None


def core(conn: Connection, project: str) -> dict | None:
    req = conn.execute(
        """SELECT r.id,r.case_version_id,r.draft_version,c.version
           FROM requirement_revisions r
           JOIN case_versions c ON c.id=r.case_version_id AND c.project_id=r.project_id
           WHERE r.project_id=? AND r.kind='approved'
             AND json_extract(c.extraction, '$.status')='ready'
           ORDER BY r.draft_version DESC LIMIT 1""",
        (project,),
    ).fetchone()
    confirmation = conn.execute(
        """SELECT id, json_extract(details,'$.lobby_version') FROM membership_events
           WHERE project_id=? AND kind='team_confirmed' ORDER BY rowid DESC LIMIT 1""",
        (project,),
    ).fetchone()
    revision = lobby_revision(conn, project)
    if not req or not confirmation or confirmation[1] != revision:
        return None
    return {
        "case_version_id": req[1],
        "case_version": req[3],
        "requirements_id": req[0],
        "requirements_version": req[2],
        "team_confirmation_id": confirmation[0],
        "lobby_version": revision,
        "authority_revision": authority_version(conn, project),
    }


def stages(conn: Connection, project: str) -> tuple:
    basis = core(conn, project)
    pre = latest(conn, project, "roles", state="approved", phase="preliminary")
    if not basis or not pre or pre["basis"] != basis:
        return basis, None, None, None, None
    concepts_basis = basis | {"preliminary_roles_id": pre["id"]}
    selection = latest(conn, project, "concepts", state="approved")
    if not selection or selection["basis"] != concepts_basis:
        return basis, pre, None, None, None
    refined_basis = concepts_basis | {"selection_id": selection["id"]}
    refined = latest(conn, project, "roles", state="approved", phase="refined")
    if not refined or refined["basis"] != refined_basis:
        return basis, pre, selection, None, None
    passport = latest(conn, project, "passport", state="approved")
    if not passport or passport["basis"] != refined_basis | {"refined_roles_id": refined["id"]}:
        passport = None
    return basis, pre, selection, refined, passport


def stage_basis(conn: Connection, project: str, kind: str, phase: str | None = None) -> dict | None:
    core_data, pre, selection, refined, _ = stages(conn, project)
    if kind == "roles" and phase == "preliminary":
        return core_data
    if not pre:
        return None
    result = core_data | {"preliminary_roles_id": pre["id"]}
    if kind == "concepts":
        return result
    if not selection:
        return None
    result["selection_id"] = selection["id"]
    if kind == "roles":
        return result
    return result | {"refined_roles_id": refined["id"]} if refined else None


def operation_versions(conn: Connection, project: str, operation: str) -> dict | None:
    if operation == "case_analysis":
        return context_versions(conn, project)
    kind = OP_KIND[operation]
    phase = "refined" if operation == "role_refinement" else "preliminary"
    basis = stage_basis(conn, project, kind, phase)
    if basis is None:
        return None
    head = latest(conn, project, kind)
    version = "concept-2.2" if operation == "concept_generation" else "launch-1"
    return basis | {
        "target_version": head["version"] if head else 0,
        "skill_revisions": {
            member: hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
            for member, profile in participants(conn, project).items()
        },
        "instruction_version": version,
        "schema_version": version,
    }
