"""Record private attempts against authorized work without mutating its state."""

import hashlib
from datetime import datetime
from sqlite3 import Connection
from typing import Annotated
from uuid import uuid4

from pydantic import Field, StringConstraints

from backend.ai.hako_context import restricted_text
from backend.api.lobby_models import LobbyModel, Version
from backend.database.store import encode
from backend.services.errors import DomainError, not_found
from backend.services.task_execution import can_execute

Outcomes = {"inconclusive", "reproduced", "not_reproduced", "reported_resolved"}


class AttemptWrite(LobbyModel):
    expected_task_version: Version
    hypothesis: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    attempted_check: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    outcome: Annotated[str, Field(min_length=1, max_length=32)]


def record_attempt(
    conn: Connection,
    project: str,
    actor: str,
    task_id: str,
    key: str,
    command: AttemptWrite,
    *,
    now: datetime,
) -> str:
    """Trusted server command. The stated outcome remains a report by its author."""
    from backend.services import sync_feed
    from backend.services.planning import _require_working_task

    member, role, epoch = sync_feed.scope_for(conn, project, actor)
    task = _require_working_task(conn, project, task_id)
    if not can_execute(task, member, role):
        raise not_found("Задача рабочего плана")
    text = (command.hypothesis, command.attempted_check)
    if command.outcome not in Outcomes or any(
        "\x00" in item or restricted_text(item) for item in text
    ):
        raise DomainError("invalid_diagnostic_attempt", "Уточните описание проверки.", 422)
    try:
        for item in text:
            item.encode("utf-8")
    except UnicodeError:
        raise DomainError(
            "invalid_diagnostic_attempt", "Уточните описание проверки.", 422
        ) from None

    scope = (project, member, epoch)
    digest = hashlib.sha256(
        encode([task_id, task["plan_id"], command.model_dump()]).encode()
    ).hexdigest()
    prior = conn.execute(
        """SELECT id,command_digest FROM hako_diagnostic_attempts
           WHERE project_id=? AND member_id=? AND membership_epoch=? AND idempotency_key=?""",
        (*scope, key),
    ).fetchone()
    if prior:
        if prior[1] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        return prior[0]
    if task["version"] != command.expected_task_version:
        raise DomainError("version_conflict", "Версия задачи изменилась.")
    attempt = str(uuid4())
    conn.execute(
        """INSERT INTO hako_diagnostic_attempts
           (id,project_id,member_id,membership_epoch,task_id,plan_id,idempotency_key,
            command_digest,hypothesis,attempted_check,outcome,created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            attempt,
            *scope,
            task_id,
            task["plan_id"],
            key,
            digest,
            *text,
            command.outcome,
            now.isoformat(),
        ),
    )
    return attempt


def recent_attempts(
    conn: Connection,
    project: str,
    member: str,
    epoch: int,
    task_id: str,
    plan_id: str,
) -> list[dict]:
    cursor = conn.execute(
        """SELECT hypothesis,attempted_check,outcome FROM hako_diagnostic_attempts
           WHERE project_id=? AND member_id=? AND membership_epoch=? AND task_id=? AND plan_id=?
           ORDER BY rowid DESC LIMIT 6""",
        (project, member, epoch, task_id, plan_id),
    )
    fields = [column[0] for column in cursor.description]
    return [{"kind": "reported_attempt"} | dict(zip(fields, row, strict=True)) for row in cursor]
