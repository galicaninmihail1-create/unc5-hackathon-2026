"""Small SQLite repository. Services group related writes in one transaction."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from backend.database.account_lifecycle import ACCOUNT_LIFECYCLE_SCHEMA, RETENTION_SCHEMA
from backend.database.cases import CASE_SCHEMA
from backend.database.conversations import CHAT_SCHEMA
from backend.database.coordination import COORDINATION_SCHEMA
from backend.database.defense import (
    DEFENSE_SCHEMA,
    OUTCOME_SCHEMA,
    PROJECT_ARCHIVE_SCHEMA,
    project_archived,
    project_completed,
)
from backend.database.delivery import DELIVERY_SCHEMA
from backend.database.discussions import (
    DISCUSSION_ANSWER_SCHEMA,
    DISCUSSION_SAFETY_SCHEMA,
    DISCUSSION_SCHEMA,
)
from backend.database.disputes import DISPUTE_CONTINUATION_SCHEMA, DISPUTE_SCHEMA
from backend.database.execution import (
    EXECUTION_SCHEMA,
    PROBLEM_EPISODE_SCHEMA,
    PROBLEM_MERGE_SCHEMA,
)
from backend.database.external_processing import (
    EXTERNAL_PROCESSING_SCHEMA,
    migrate_dialogue_consents,
    migrate_projection_consents,
)
from backend.database.governance import GOVERNANCE_SCHEMA
from backend.database.guests import GUEST_SCHEMA
from backend.database.hako import (
    ACTOR_TURNS_SCHEMA,
    HAKO_SCHEMA,
    QUEUE_TURNS_SCHEMA,
    SCOPED_USAGE_SCHEMA,
)
from backend.database.hako_diagnostics import DIAGNOSTIC_SCHEMA
from backend.database.hako_dialogue import TEAM_ANSWER_BASIS_SCHEMA, migrate_dialogue
from backend.database.hako_memory import migrate_memory
from backend.database.hako_mini import MINI_SCHEMA
from backend.database.hako_tools import TOOL_PROFILE_SCHEMA
from backend.database.identity import IDENTITY_SCHEMA
from backend.database.launch import (
    LAUNCH_SCHEMA,
    OPERATIONS,
    _rebuild_hako,
    migrate_hako,
    migrate_planning_jobs,
)
from backend.database.learning import LEARNING_SCHEMA
from backend.database.lobby import LOBBY_SCHEMA
from backend.database.membership import MEMBERSHIP_SCHEMA, active_role, live_project_sql
from backend.database.mentor import (
    MENTOR_FEEDBACK_SCHEMA,
    MENTOR_QUESTIONS_SCHEMA,
    MENTOR_SCOPE_SCHEMA,
    REVIEW_SCOPE_SCHEMA,
)
from backend.database.personal_data import PERSONAL_DATA_SCHEMA
from backend.database.planning import PLANNING_SCHEMA
from backend.database.results import RESULT_SCHEMA
from backend.database.sync import MARKERS, SYNC_SCHEMA
from backend.database.technical import TECHNICAL_SCHEMA
from backend.database.verification import VERIFICATION_SCHEMA
from backend.services.errors import DomainError, not_found

project_scope: ContextVar[tuple[str, str, str] | None] = ContextVar("project_scope", default=None)
project_write_scope: ContextVar[tuple[str, str | None, bool] | None] = ContextVar(
    "project_write_scope", default=None
)

TABLES = frozenset({"projects", "tasks", "sprints", "ceremonies", "coach_replies"})
SCHEMA_VERSION = 45

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL CHECK(json_valid(data))
)""",
    """CREATE TABLE IF NOT EXISTS sprints (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    data TEXT NOT NULL CHECK(json_valid(data)),
    UNIQUE(id, project_id)
)""",
    """CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sprint_id TEXT,
    story_id TEXT,
    data TEXT NOT NULL CHECK(json_valid(data)),
    FOREIGN KEY(sprint_id, project_id) REFERENCES sprints(id, project_id),
    UNIQUE(project_id, story_id)
)""",
    """CREATE TABLE IF NOT EXISTS artifacts (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version > 0),
    updated_at TEXT NOT NULL,
    data TEXT NOT NULL CHECK(json_valid(data)),
    PRIMARY KEY(project_id, kind)
)""",
    """CREATE TABLE IF NOT EXISTS ceremonies (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    sprint_id TEXT NOT NULL,
    data TEXT NOT NULL CHECK(json_valid(data)),
    FOREIGN KEY(sprint_id, project_id) REFERENCES sprints(id, project_id) ON DELETE CASCADE
)""",
    """CREATE TABLE IF NOT EXISTS coach_replies (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    data TEXT NOT NULL CHECK(json_valid(data))
)""",
    "CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id)",
    "CREATE INDEX IF NOT EXISTS idx_sprints_project ON sprints(project_id)",
    "CREATE INDEX IF NOT EXISTS idx_ceremonies_project ON ceremonies(project_id)",
    "CREATE INDEX IF NOT EXISTS idx_ceremonies_sprint ON ceremonies(sprint_id)",
    "CREATE INDEX IF NOT EXISTS idx_coach_project ON coach_replies(project_id)",
)


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class Repository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def get(self, table: str, record_id: str) -> dict | None:
        assert table in TABLES
        row = self.connection.execute(
            f"SELECT data FROM {table} WHERE id = ?", (record_id,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, table: str, project_id: str | None = None) -> list[dict]:
        assert table in TABLES
        if project_id is None:
            rows = self.connection.execute(f"SELECT data FROM {table} ORDER BY rowid").fetchall()
        else:
            rows = self.connection.execute(
                f"SELECT data FROM {table} WHERE project_id = ? ORDER BY rowid", (project_id,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def project_page(self, offset: int, limit: int, user_id: str) -> list[dict]:
        # SQLite binds signed 64-bit integers; a larger offset is past every row.
        if offset > 2**63 - 1:
            return []
        rows = self.connection.execute(
            f"""SELECT p.data FROM projects p
               JOIN project_memberships m ON m.project_id = p.id AND m.user_id = ?
               WHERE m.state = 'active' AND {live_project_sql(self.connection, "p.id")}
               ORDER BY p.rowid LIMIT ? OFFSET ?""",
            (user_id, limit, offset),
        )
        return [json.loads(data) for (data,) in rows]

    def linked_stories(self, project_id: str) -> set[str]:
        rows = self.connection.execute(
            "SELECT story_id FROM tasks WHERE project_id = ? AND story_id IS NOT NULL",
            (project_id,),
        )
        return {story_id for (story_id,) in rows}

    def story_has_task(self, project_id: str, story_id: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM tasks WHERE project_id = ? AND story_id = ?", (project_id, story_id)
        ).fetchone()
        return row is not None

    def tasks_by_id(self, project_id: str, task_ids: list[str]) -> dict[str, dict]:
        if not task_ids:
            return {}
        placeholders = ", ".join("?" for _ in task_ids)
        rows = self.connection.execute(
            f"SELECT id, data FROM tasks WHERE project_id = ? AND id IN ({placeholders})",
            (project_id, *task_ids),
        )
        return {task_id: json.loads(data) for task_id, data in rows}

    def sprint_completed(self, sprint_id: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM sprints WHERE id = ? AND json_extract(data, '$.status') = 'completed'",
            (sprint_id,),
        ).fetchone()
        return row is not None

    def active_sprint_id(self, project_id: str) -> str | None:
        row = self.connection.execute(
            "SELECT id FROM sprints WHERE project_id = ? AND json_extract(data, '$.status') "
            "= 'active' LIMIT 1",
            (project_id,),
        ).fetchone()
        return row[0] if row else None

    def legacy_tasks(self, project_id: str) -> list[dict]:
        return [
            json.loads(data)
            for (data,) in self.connection.execute(
                """SELECT t.data FROM tasks t WHERE t.project_id=?
                   AND NOT EXISTS (SELECT 1 FROM plan_tasks p WHERE p.task_id=t.id)
                   ORDER BY t.rowid""",
                (project_id,),
            )
        ]

    def task_states(self, project_id: str) -> list[dict]:
        rows = self.connection.execute(
            """SELECT t.sprint_id, json_extract(t.data, '$.status') FROM tasks t
               WHERE t.project_id=?
               AND NOT EXISTS (SELECT 1 FROM plan_tasks p WHERE p.task_id=t.id)""",
            (project_id,),
        )
        return [{"sprint_id": sprint_id, "status": status} for sprint_id, status in rows]

    def sprint_dailies(self, sprint_id: str) -> list[dict]:
        rows = self.connection.execute(
            "SELECT data FROM ceremonies WHERE sprint_id = ? AND json_extract(data, '$.kind') "
            "= 'daily' ORDER BY rowid",
            (sprint_id,),
        )
        return [json.loads(data) for (data,) in rows]

    def daily_outside(self, sprint_id: str, start: str, end: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM ceremonies WHERE sprint_id = ? "
            "AND json_extract(data, '$.kind') = 'daily' "
            "AND json_extract(data, '$.occurred_on') NOT BETWEEN ? AND ? LIMIT 1",
            (sprint_id, start, end),
        ).fetchone()
        return row is not None

    def artifacts(self, project_id: str) -> dict[str, dict]:
        rows = self.connection.execute(
            "SELECT kind, data, version FROM artifacts WHERE project_id = ?", (project_id,)
        )
        return {
            kind: {"data": json.loads(data), "version": version} for kind, data, version in rows
        }

    def saved_kinds(self, project_id: str) -> set[str]:
        rows = self.connection.execute(
            "SELECT kind FROM artifacts WHERE project_id = ?", (project_id,)
        )
        return {kind for (kind,) in rows}

    def save(self, table: str, record: dict) -> dict:
        assert table in TABLES
        columns = {"id": record["id"], "data": encode(record)}
        if table != "projects":
            columns["project_id"] = record["project_id"]
        if table in {"tasks", "ceremonies"}:
            columns["sprint_id"] = record["sprint_id"]
        if table == "tasks":
            columns["story_id"] = record["story_id"]
        names = ", ".join(columns)
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{name} = excluded.{name}" for name in columns if name != "id")
        self.connection.execute(
            f"INSERT INTO {table} ({names}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}",
            tuple(columns.values()),
        )
        return record

    def delete(self, table: str, record_id: str) -> None:
        assert table in TABLES
        self.connection.execute(f"DELETE FROM {table} WHERE id = ?", (record_id,))

    def artifact(self, project_id: str, kind: str) -> dict | None:
        row = self.connection.execute(
            "SELECT data, version, updated_at FROM artifacts WHERE project_id = ? AND kind = ?",
            (project_id, kind),
        ).fetchone()
        if not row:
            return None
        return {
            "project_id": project_id,
            "kind": kind,
            "data": json.loads(row[0]),
            "version": row[1],
            "updated_at": row[2],
        }

    def save_artifact(self, record: dict) -> dict:
        self.connection.execute(
            "INSERT INTO artifacts (project_id, kind, data, version, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(project_id, kind) DO UPDATE SET "
            "data = excluded.data, version = excluded.version, updated_at = excluded.updated_at",
            (
                record["project_id"],
                record["kind"],
                encode(record["data"]),
                record["version"],
                record["updated_at"],
            ),
        )
        return record


class Database:
    def __init__(self, path: str) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(write=True) as repo:
            connection = repo.connection
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("Database schema is newer than this application")
            # executescript would commit the open transaction before running DDL.
            for statement in SCHEMA:
                connection.execute(statement)
            if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise RuntimeError("SQLite integrity check failed")
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("Database contains broken foreign keys")
            mismatch = connection.execute(
                "SELECT 1 FROM tasks WHERE sprint_id IS NOT json_extract(data, '$.sprint_id') "
                "OR json_type(data, '$.sprint_id') IS NULL LIMIT 1"
            ).fetchone()
            if mismatch:
                raise RuntimeError("Task sprint assignment differs between the row and its JSON")
            if version == 1:
                # v1 kept a completed sprint assigned when a finished task was reopened.
                connection.execute(
                    "UPDATE tasks SET sprint_id = NULL, data = json_set(data, '$.sprint_id', NULL) "
                    "WHERE sprint_id IS NOT NULL AND json_extract(data, '$.status') "
                    "IN ('todo', 'in_progress', 'review') AND EXISTS ("
                    "SELECT 1 FROM sprints WHERE id = tasks.sprint_id "
                    "AND project_id = tasks.project_id AND json_extract(data, '$.status') "
                    "= 'completed')"
                )
            if version < 3:
                for statement in IDENTITY_SCHEMA:
                    connection.execute(statement)
            if version < 4:
                for statement in MEMBERSHIP_SCHEMA:
                    connection.execute(statement)
            if version < 5:
                for statement in LOBBY_SCHEMA:
                    connection.execute(statement)
            if version < 6:
                for statement in CASE_SCHEMA:
                    connection.execute(statement)
            if version < 7:
                for statement in HAKO_SCHEMA:
                    connection.execute(statement)
            if version < 8:
                for statement in LAUNCH_SCHEMA:
                    connection.execute(statement)
                migrate_hako(connection)
            if version < 9:
                for statement in PLANNING_SCHEMA:
                    connection.execute(statement)
                migrate_planning_jobs(connection)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Planning migration left broken foreign keys")
            if version < 10:
                for statement in EXECUTION_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Execution migration left broken foreign keys")
            if version < 11:
                for statement in RESULT_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Result migration left broken foreign keys")
            if version < 12:
                job_ddl = connection.execute(
                    "SELECT sql FROM sqlite_master WHERE name='ai_jobs'"
                ).fetchone()[0]
                if "result_review" not in job_ddl:
                    _rebuild_hako(
                        connection,
                        11,
                        (*OPERATIONS, "plan_generation", "result_review"),
                        applied_plan=True,
                    )
                for statement in VERIFICATION_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Verification migration left broken foreign keys")
            if version < 13:
                for statement in TECHNICAL_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Technical migration left broken foreign keys")
            if version < 14:
                from backend.services.sync_publish import seed_observations

                for statement in (*SYNC_SCHEMA, *MARKERS):
                    connection.execute(statement)
                seed_observations(connection)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Synchronization migration left broken foreign keys")
            if version < 15:
                for statement in CHAT_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Conversation migration left broken foreign keys")
            if version < 16:
                migrate_dialogue(connection)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Dialogue migration left broken foreign keys")
            if version < 17:
                migrate_memory(connection)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Personal memory migration left broken foreign keys")
            if version < 18 <= SCHEMA_VERSION:
                connection.execute(TEAM_ANSWER_BASIS_SCHEMA)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Team answer migration left broken foreign keys")
            if version < 19 <= SCHEMA_VERSION:
                for statement in (*MINI_SCHEMA, *DISCUSSION_SCHEMA):
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError(
                        "Discussion and mini-dialogue migration left broken foreign keys"
                    )
            if version < 20 <= SCHEMA_VERSION:
                for statement in DIAGNOSTIC_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Hako diagnostics migration left broken foreign keys")
            if version < 21 <= SCHEMA_VERSION:
                for statement in DISPUTE_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Moderation migration left broken foreign keys")
            if version < 22 <= SCHEMA_VERSION:
                for statement in (*DISPUTE_CONTINUATION_SCHEMA, *PROBLEM_EPISODE_SCHEMA):
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Problem and dispute migration left broken foreign keys")
            if version < 23 <= SCHEMA_VERSION:
                for statement in GOVERNANCE_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Governance migration left broken foreign keys")
            if version < 24 <= SCHEMA_VERSION:
                for statement in EXTERNAL_PROCESSING_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("External processing migration left broken foreign keys")
            if version < 25 <= SCHEMA_VERSION:
                for statement in (
                    "ALTER TABLE governance_proposals ADD COLUMN urgency_reason TEXT",
                    *TOOL_PROFILE_SCHEMA,
                    QUEUE_TURNS_SCHEMA,
                    *MENTOR_QUESTIONS_SCHEMA,
                    *DEFENSE_SCHEMA,
                    *PERSONAL_DATA_SCHEMA,
                ):
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Tool profile migration left broken foreign keys")
            if version < 26 <= SCHEMA_VERSION:
                connection.execute(ACTOR_TURNS_SCHEMA)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Hako queue migration left broken foreign keys")
            if version < 27 <= SCHEMA_VERSION:
                for statement in ACCOUNT_LIFECYCLE_SCHEMA:
                    connection.execute(statement)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Account lifecycle migration left broken foreign keys")
            if version < 28 <= SCHEMA_VERSION:
                connection.execute(GUEST_SCHEMA)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Guest migration left broken foreign keys")
            if version < 29 <= SCHEMA_VERSION:
                connection.execute(OUTCOME_SCHEMA)
                connection.execute(
                    "ALTER TABLE chat_mini_questions ADD COLUMN source_blocker_id TEXT"
                )
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Project outcome migration left broken foreign keys")
            if version < 30 <= SCHEMA_VERSION:
                connection.execute(
                    "ALTER TABLE discussion_moderation ADD COLUMN context TEXT "
                    "CHECK(context IS NULL OR json_valid(context))"
                )
            if version < 31 <= SCHEMA_VERSION:
                connection.execute(
                    "ALTER TABLE personal_data_exports ADD COLUMN sections TEXT NOT NULL "
                    "DEFAULT '[\"profile\"]' CHECK(json_valid(sections))"
                )
            if version < 32 <= SCHEMA_VERSION:
                migrate_dialogue_consents(connection)
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError("Dialogue consent migration left broken foreign keys")
            if version < 33 <= SCHEMA_VERSION:
                for statement in SCOPED_USAGE_SCHEMA:
                    connection.execute(statement)
            if version < 34 <= SCHEMA_VERSION:
                for statement in PROJECT_ARCHIVE_SCHEMA:
                    connection.execute(statement)
                connection.execute(
                    "ALTER TABLE discussion_ballots ADD COLUMN expressed_dissent INTEGER NOT NULL "
                    "DEFAULT 0 CHECK(expressed_dissent IN (0,1))"
                )
                connection.execute(
                    """UPDATE discussion_ballots SET expressed_dissent=1 WHERE decision='refuse'
                       AND proposal_id IN (
                           SELECT id FROM discussion_proposals WHERE kind='close'
                       )"""
                )
            if version < 35 <= SCHEMA_VERSION:
                for statement in PROBLEM_MERGE_SCHEMA:
                    connection.execute(statement)
            if version < 36 <= SCHEMA_VERSION:
                for statement in DISCUSSION_ANSWER_SCHEMA:
                    connection.execute(statement)
            if version < 37 <= SCHEMA_VERSION:
                for statement in COORDINATION_SCHEMA:
                    connection.execute(statement)
            if version < 38 <= SCHEMA_VERSION:
                for statement in LEARNING_SCHEMA:
                    connection.execute(statement)
            if version < 39 <= SCHEMA_VERSION:
                for statement in DELIVERY_SCHEMA:
                    connection.execute(statement)
            if version < 40 <= SCHEMA_VERSION:
                for statement in MENTOR_FEEDBACK_SCHEMA:
                    connection.execute(statement)
            if version < 41 <= SCHEMA_VERSION:
                for statement in DISCUSSION_SAFETY_SCHEMA:
                    connection.execute(statement)
            if version < 42 <= SCHEMA_VERSION:
                migrate_projection_consents(connection)
            if version < 43 <= SCHEMA_VERSION:
                for statement in RETENTION_SCHEMA:
                    connection.execute(statement)
            if version < 44 <= SCHEMA_VERSION:
                for statement in MENTOR_SCOPE_SCHEMA:
                    connection.execute(statement)
            if version < 45 <= SCHEMA_VERSION:
                for statement in REVIEW_SCOPE_SCHEMA:
                    connection.execute(statement)
            if version != SCHEMA_VERSION:
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[Repository]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            if scope := project_scope.get():
                project_id, user_id, expected_role = scope
                role = active_role(connection, project_id, user_id)
                if role is None:
                    raise not_found("Проект")
                if role != expected_role:
                    raise DomainError("forbidden", "Полномочия изменились.", 403)
            if write and (mutation := project_write_scope.get()):
                project, token, active_work = mutation
                archived = project_archived(connection, project)
                if archived or (active_work and project_completed(connection, project)):
                    from backend.services.auth import user_for_session

                    actor = user_for_session(connection, token)
                    if active_role(connection, project, actor.id) is None:
                        raise not_found("Проект")
                    if archived:
                        raise DomainError("project_archived", "Проект доступен только для чтения.")
                    raise DomainError("project_completed", "Рабочий этап проекта завершён.")
            yield Repository(connection)
            if write and connection.execute("PRAGMA user_version").fetchone()[0] >= 14:
                from backend.services.sync_publish import flush

                flush(connection)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()
