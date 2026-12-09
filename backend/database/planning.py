"""SQLite v9 planning revisions, approval lineage and working graph."""

import hashlib
import json
from sqlite3 import Connection

from backend.database.launch import participants, stages

PLANNING_SCHEMA = (
    """CREATE TABLE plan_versions (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        passport_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version > 0),
        state TEXT NOT NULL CHECK(state IN ('draft','approved')),
        draft_id TEXT,
        author_id TEXT NOT NULL REFERENCES users(id),
        created_at TEXT NOT NULL,
        reason TEXT NOT NULL,
        basis TEXT NOT NULL CHECK(json_valid(basis)),
        data TEXT NOT NULL CHECK(json_valid(data)),
        validation TEXT NOT NULL CHECK(json_valid(validation)),
        risk_reason TEXT,
        source TEXT NOT NULL CHECK(source IN ('manual','hako')),
        CHECK((state='approved') = (draft_id IS NOT NULL)),
        UNIQUE(id,project_id),
        UNIQUE(project_id,version),
        FOREIGN KEY(passport_id,project_id) REFERENCES launch_versions(id,project_id),
        FOREIGN KEY(draft_id,project_id) REFERENCES plan_versions(id,project_id)
    )""",
    "CREATE UNIQUE INDEX idx_one_working_plan ON plan_versions(project_id) WHERE state='approved'",
    """CREATE TABLE plan_approval_requests (
        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        input TEXT NOT NULL CHECK(json_valid(input)),
        plan_id TEXT NOT NULL,
        PRIMARY KEY(project_id,key),
        FOREIGN KEY(plan_id,project_id) REFERENCES plan_versions(id,project_id)
    )""",
    """CREATE TABLE plan_milestones (
        id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        local_id TEXT NOT NULL,
        data TEXT NOT NULL CHECK(json_valid(data)),
        UNIQUE(id,project_id,plan_id),
        UNIQUE(plan_id,local_id),
        FOREIGN KEY(plan_id,project_id) REFERENCES plan_versions(id,project_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE plan_tasks (
        task_id TEXT PRIMARY KEY NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        local_id TEXT NOT NULL,
        milestone_id TEXT,
        UNIQUE(task_id,project_id,plan_id),
        UNIQUE(plan_id,local_id),
        FOREIGN KEY(task_id,project_id) REFERENCES tasks(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(plan_id,project_id) REFERENCES plan_versions(id,project_id) ON DELETE CASCADE,
        FOREIGN KEY(milestone_id,project_id,plan_id)
            REFERENCES plan_milestones(id,project_id,plan_id)
    )""",
    """CREATE TABLE task_dependencies (
        task_id TEXT NOT NULL,
        prerequisite_id TEXT NOT NULL,
        project_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        CHECK(task_id<>prerequisite_id),
        PRIMARY KEY(task_id,prerequisite_id),
        FOREIGN KEY(task_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id) ON DELETE CASCADE,
        FOREIGN KEY(prerequisite_id,project_id,plan_id)
            REFERENCES plan_tasks(task_id,project_id,plan_id) ON DELETE CASCADE
    )""",
    "CREATE INDEX idx_dependencies_project ON task_dependencies(project_id, task_id)",
    "CREATE INDEX idx_dependencies_prerequisite ON task_dependencies(prerequisite_id, task_id)",
)


def basis(conn: Connection, project: str) -> dict | None:
    _, _, _, _, passport = stages(conn, project)
    if passport is None:
        return None
    return passport["basis"] | {
        "passport_id": passport["id"],
        "passport_version": passport["version"],
        "event": passport["data"]["event"],
        "mentor_reviewer_ids": sorted(mentor_reviewer_ids(conn, project)),
        "skill_revisions": {
            member: hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
            for member, profile in participants(conn, project).items()
        },
    }


def mentor_reviewer_ids(conn: Connection, project: str) -> set[str]:
    return {
        id_
        for (id_,) in conn.execute(
            "SELECT id FROM project_memberships WHERE project_id=? "
            "AND role='mentor' AND state='active'",
            (project,),
        )
    }


def plan_version(
    conn: Connection, project: str, *, state: str | None = None, id_: str | None = None
):
    cursor = conn.execute(
        """SELECT * FROM plan_versions WHERE project_id=?
           AND (? IS NULL OR state=?) AND (? IS NULL OR id=?)
           ORDER BY version DESC LIMIT 1""",
        (project, state, state, id_, id_),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return decode_plan(cursor, row)


def decode_plan(cursor, row) -> dict:
    plan = dict(zip((column[0] for column in cursor.description), row, strict=True))
    for field in ("basis", "data", "validation"):
        plan[field] = json.loads(plan[field])
    return plan
