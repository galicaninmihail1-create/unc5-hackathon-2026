"""Transactional SQLite queue and request accounting for Hako."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from itertools import islice
from sqlite3 import Connection, Row
from time import time
from uuid import uuid4

from backend.ai.case_analysis import AnalysisReply, make_context
from backend.ai.hako_context import check_material
from backend.ai.hako_core import prompt_versions
from backend.ai.launch_analysis import build_launch_context
from backend.config import Settings
from backend.database.defense import project_archived, project_completed
from backend.database.hako import context_versions, daily_reserved_calls
from backend.database.launch import operation_versions
from backend.database.mentor import review_source
from backend.database.planning import basis as planning_basis
from backend.database.store import Database, encode, project_scope
from backend.services import (
    discussion_dialogue,
    external_processing,
    external_projection,
    governance_policy,
    hako_dialogue,
)
from backend.services.cases import _case, _current_case
from backend.services.critical_review import input_for, prompt_context
from backend.services.errors import DomainError, not_found
from backend.services.hako_public import public_basis, public_error
from backend.services.plan_calendar import utc_now

ACTIVE = ("queued", "running")
RETRYABLE = {"ai_rate_limited", "ai_connect_failed", "ai_preflight_timeout"}
DEFENSE_HORIZON_SECONDS = 48 * 3600
PRIORITY_MAX_WAIT_SECONDS = 120
DEFENSE_JOB = "json_extract(j.input, '$.guide.purpose')='defense_review'"
SAFE_ERRORS = RETRYABLE | {
    "ai_timeout",
    "ai_unavailable",
    "ai_not_configured",
    "ai_context_too_large",
    "ai_response_invalid",
    "ai_budget_exhausted",
    "ai_disabled",
}


def _defense_job(row: Row) -> bool:
    return json.loads(row["input"]).get("guide", {}).get("purpose") == "defense_review"


def _scoped_usage(conn: Connection, field: str, identifier: str, day: int) -> tuple[int, int]:
    return tuple(
        conn.execute(
            f"""SELECT count(*),coalesce(sum(charged_defense),0) FROM ai_usage
            WHERE {field}=? AND reserved_at>=? AND outcome IS NOT 'not_sent'""",
            (identifier, day),
        ).fetchone()
    )


def iso(value: float | None) -> str | None:
    return datetime.fromtimestamp(value, tz=UTC).isoformat() if value is not None else None


def _operation_input(conn: Connection, project: str, operation: str) -> dict | None:
    if operation == "plan_generation":
        current = planning_basis(conn, project)
        head = conn.execute(
            "SELECT version,state FROM plan_versions WHERE project_id=? "
            "ORDER BY version DESC LIMIT 1",
            (project,),
        ).fetchone()
        if current is None or head and head[1] == "approved":
            return None
        return current | {
            "operation": operation,
            "target_version": head[0] if head else 0,
            "instruction_version": "plan-2.2",
            "schema_version": "plan-2.2",
        }
    versions = operation_versions(conn, project, operation)
    if versions is not None and operation != "case_analysis":
        versions["operation"] = operation
    return versions


def _draft_authority(conn: Connection, project: str) -> dict:
    # Bind collective suggestions to the electorate, without sending the roster to the model.
    state = governance_policy.explicit(conn, project)
    if not state or state[1] not in {"collective", "delegated"}:
        return {}
    basis = encode([state[2], sorted(governance_policy.participants(conn, project).items())])
    return {"draft_authority": hashlib.sha256(basis.encode()).hexdigest()}


def _versioned_input(versions: dict, operation: str, settings: Settings) -> dict:
    return versions | {
        "model": settings.hako_model,
        "prompt_versions": asdict(prompt_versions(operation)),
    }


@dataclass(frozen=True, slots=True)
class PreparedContext:
    project_id: str
    actor_id: str
    operation: str
    as_of: datetime
    text: str = field(repr=False)
    validation: dict = field(repr=False)
    dialogue_source: tuple[str, str] | None = None
    job_id: str | None = None
    token: str | None = field(default=None, repr=False)
    clock: Callable[[], float] = field(default=time, repr=False, compare=False)
    scoped: bool = False
    pinned_grant: str | None = field(default=None, repr=False)


def _dialogue_projection(
    conn, project, actor, thread, source, guide=None, group_period=None, *, requested_at
):
    if group_period is not None:
        return discussion_dialogue.project_context(
            conn, project, actor, thread, source, group_period, requested_at, guide
        )
    return hako_dialogue.project_context(conn, project, actor, thread, source, guide, requested_at)


def _group_period(payload):
    basis = payload.get("group_basis")
    return basis.get("period_id") if isinstance(basis, dict) else None


def fresh(conn: Connection, job: Row, settings: Settings, *, task: dict | None = None) -> bool:
    if project_archived(conn, job["project_id"]) or (
        job["operation"] != "conversation" and project_completed(conn, job["project_id"])
    ):
        return False
    payload = json.loads(job["input"])
    if (
        job["state"] != "running"
        and external_processing.dependencies(conn, job["id"], payload) is None
    ):
        return False
    if job["operation"] == "conversation":
        if "mentor_overview" in payload:
            from backend.services import mentor_overview

            try:
                versions = mentor_overview.versions(conn, job)
            except (DomainError, KeyError, TypeError):
                return False
            return _versioned_input(versions, "conversation", settings) == payload
        if (payload.get("guide") or _group_period(payload)) and project_completed(
            conn, job["project_id"]
        ):
            return False
        try:
            current, _ = _dialogue_projection(
                conn,
                job["project_id"],
                job["actor_id"],
                payload["thread_id"],
                payload["source_id"],
                payload.get("guide"),
                _group_period(payload),
                requested_at=job["created_at"],
            )
        except DomainError:
            return False
        return _versioned_input(current, "conversation", settings) == payload
    if job["operation"] == "result_review":
        built = input_for(conn, job["project_id"], payload["result_id"], job["actor_id"], task=task)
        current = built[0] if built else None
    else:
        current = _operation_input(conn, job["project_id"], job["operation"])
    return (
        current is not None
        and governance_policy.can_prepare(conn, job["project_id"], job["actor_id"])
        and _versioned_input(
            current | _draft_authority(conn, job["project_id"]), job["operation"], settings
        )
        == payload
    )


def visible_job(conn: Connection, job: Row) -> bool:
    if job["operation"] == "conversation":
        return False
    scope = project_scope.get()
    if not scope or scope[2] != "mentor":
        return True
    if job["operation"] != "result_review":
        return False
    return (
        conn.execute(
            f"""SELECT 1 FROM {review_source(conn)} r JOIN project_memberships m ON m.id=r.member_id
           WHERE r.task_id=? AND r.project_id=? AND m.user_id=? AND m.state='active'""",
            (json.loads(job["input"])["task_id"], job["project_id"], scope[1]),
        ).fetchone()
        is not None
    )


def job_view(conn: Connection, row: Row, settings: Settings, *, task: dict | None = None) -> dict:
    state = row["state"]
    proposal = conn.execute(
        "SELECT id, review_status FROM ai_proposals WHERE job_id=?", (row["id"],)
    ).fetchone()
    if not external_processing.current_receipt(conn, row["id"]):
        state, proposal = "stale", None
    if (
        state in (*ACTIVE, "succeeded")
        and (proposal is None or proposal[1] == "pending")
        and not fresh(conn, row, settings, task=task)
    ):
        state = "stale"
    error = None
    if state == "stale":
        error = "context_changed"
    elif state == "failed":
        error = public_error(row["error_code"]) or "ai_failed"
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "actor_id": row["actor_id"],
        "case_version_id": row["case_version_id"],
        "operation": row["operation"],
        "state": state,
        "error_code": error,
        "proposal_id": proposal[0] if proposal else None,
        "created_at": iso(row["created_at"]),
        "started_at": iso(row["started_at"]),
        "finished_at": iso(row["finished_at"]),
        "basis": public_basis(row["case_version_id"], json.loads(row["input"])),
    }


def lobby_analysis(conn: Connection, project: str, case_id: str | None, settings: Settings) -> dict:
    conn.row_factory = Row
    job = conn.execute(
        """SELECT * FROM ai_jobs WHERE project_id=? AND case_version_id=?
           AND operation='case_analysis'
           ORDER BY rowid DESC LIMIT 1""",
        (project, case_id),
    ).fetchone()
    if not case_id:
        status = "missing"
    elif job:
        view = job_view(conn, job, settings)
        status = view["state"]
        if (status in ACTIVE and not settings.case_ai_available()) or (
            status == "failed" and view["error_code"] == "ai_unavailable"
        ):
            status = "unavailable"
    else:
        status = "not_requested" if settings.case_ai_available() else "unavailable"
    versions = context_versions(conn, project)
    payload = (
        encode(
            _versioned_input(versions | _draft_authority(conn, project), "case_analysis", settings)
        )
        if versions
        else None
    )
    candidates = conn.execute(
        """SELECT j.id, j.actor_id FROM ai_proposals p JOIN ai_jobs j ON j.id=p.job_id
           JOIN project_memberships m ON m.project_id=j.project_id AND m.user_id=j.actor_id
           WHERE p.project_id=? AND j.input=? AND j.operation='case_analysis'
           AND p.validation_status='valid'
           AND p.review_status='pending' AND m.state='active'
           AND j.state='succeeded'""",
        (project, payload),
    )
    return {
        "case_analysis_status": status,
        "case_analysis_job_id": job["id"] if job else None,
        "has_case_proposals": any(
            governance_policy.can_prepare(conn, project, r[1])
            and external_processing.current_receipt(conn, r[0])
            for r in candidates
        ),
    }


def operation_state(conn: Connection, project: str, operation: str, settings: Settings) -> dict:
    conn.row_factory = Row
    row = conn.execute(
        """SELECT * FROM ai_jobs WHERE project_id=? AND operation=?
           ORDER BY rowid DESC LIMIT 1""",
        (project, operation),
    ).fetchone()
    if row is None:
        return {"state": "not_requested", "job_id": None}
    public = job_view(conn, row, settings)
    return {
        "state": public["state"],
        "job_id": public["id"],
        "proposal_id": public["proposal_id"],
        "error_code": public["error_code"],
    }


def launch_ai_state(conn: Connection, project: str, settings: Settings) -> dict:
    return {
        operation: operation_state(conn, project, operation, settings)
        for operation in ("role_suggestion", "concept_generation", "role_refinement")
    }


class JobService:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        clock: Callable[[], float] = time,
        planning_clock: Callable[[], datetime] = utc_now,
        *,
        offline_dialogue: bool = False,
    ) -> None:
        self.database, self.settings, self.clock = database, settings, clock
        self.planning_clock = planning_clock
        self.offline_dialogue = offline_dialogue
        self.timeout = min(settings.ai_timeout_seconds, 120)
        self.lease_seconds = 2 * self.timeout + 30

    def enqueue(
        self,
        conn: Connection,
        project: str,
        actor: str,
        case_id: str,
        *,
        key: str | None = None,
        force: bool = False,
        operation: str = "case_analysis",
        result_id: str | None = None,
    ) -> dict:
        conn.row_factory = Row
        governance_policy.require_preparation(conn, project, actor)
        if result_id:
            built = input_for(conn, project, result_id, actor)
            if built is None:
                raise DomainError("result_context_stale", "Нужна актуальная критическая редакция.")
            versions = built[0]
            case_id = versions["case_version_id"]
        else:
            versions = _operation_input(conn, project, operation)
        if key:
            replay = conn.execute(
                """SELECT j.*, r.request_force FROM ai_job_requests r
                   JOIN ai_jobs j ON j.id=r.job_id
                   WHERE r.project_id=? AND r.key=?""",
                (project, key),
            ).fetchone()
            if replay:
                same = (
                    replay["case_version_id"] == case_id
                    and replay["operation"] == operation
                    and bool(replay["request_force"]) == force
                    and json.loads(replay["input"]).get("result_id") == result_id
                    and (not result_id or replay["actor_id"] == actor)
                )
                if not same:
                    raise DomainError(
                        "idempotency_conflict", "Ключ уже использован для другого запроса."
                    )
                return job_view(conn, replay, self.settings)
        if not versions and operation != "case_analysis":
            raise DomainError("launch_prerequisites", "Подтвердите актуальные данные запуска.")
        if not versions or versions["case_version_id"] != case_id:
            raise DomainError("stale_case_version", "Выберите текущую редакцию кейса.")
        if operation == "case_analysis" and versions["extraction_status"] != "ready":
            raise DomainError("case_text_unavailable", "Добавьте читаемый текст кейса.")
        authority = _draft_authority(conn, project)
        payload = encode(_versioned_input(versions | authority, operation, self.settings))
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()
        now = self.clock()
        conn.execute(
            """UPDATE ai_jobs SET state='stale', error_code='authority_changed', finished_at=?,
               attempt_token=NULL, lease_until=NULL
               WHERE project_id=? AND actor_id<>? AND operation<>'conversation'
                 AND (? IS NULL OR json_extract(input,'$.draft_authority') IS NOT ?)
                 AND state IN ('queued','running')""",
            (
                now,
                project,
                actor,
                authority.get("draft_authority"),
                authority.get("draft_authority"),
            ),
        )
        existing = conn.execute(
            """SELECT * FROM ai_jobs WHERE project_id=? AND fingerprint=? AND operation=? AND
               (state IN ('queued','running') OR (state='succeeded' AND (actor_id=? OR ?) AND ?=0))
               ORDER BY rowid DESC LIMIT 1""",
            (project, fingerprint, operation, actor, bool(authority), force),
        ).fetchone()
        if existing and not external_processing.current_receipt(conn, existing["id"]):
            self._end(conn, existing["id"], "stale", "context_changed", now)
            existing = None
        if existing:
            if key:
                self._bind_key(conn, project, key, case_id, force, existing["id"])
            return job_view(conn, existing, self.settings)
        state, error = "queued", None
        if project_completed(conn, project):
            state, error = "failed", "ai_unavailable"
        elif not self.settings.case_ai_available():
            state, error = "failed", "ai_disabled"
        elif (
            conn.execute(
                """SELECT count(*) FROM ai_jobs WHERE operation<>'conversation'
                   AND state IN ('queued','running')"""
            ).fetchone()[0]
            >= self.settings.hako_queue_limit
        ):
            if key:
                raise DomainError("ai_queue_full", "Очередь анализа заполнена.", 429)
            state, error = "failed", "ai_queue_full"
        id_ = str(uuid4())
        conn.execute(
            """INSERT INTO ai_jobs(id, project_id, actor_id, case_version_id, operation, state,
                   input, fingerprint, max_attempts, created_at, next_attempt_at,
                   finished_at, error_code)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                id_,
                project,
                actor,
                case_id,
                operation,
                state,
                payload,
                fingerprint,
                self.settings.hako_max_attempts,
                now,
                now,
                now if error else None,
                error,
            ),
        )
        if key:
            self._bind_key(conn, project, key, case_id, force, id_)
        return job_view(conn, self._get(conn, id_), self.settings)

    @staticmethod
    def _bind_key(
        conn: Connection,
        project: str,
        key: str,
        case_id: str,
        force: bool,
        job: str,
    ) -> None:
        conn.execute(
            "INSERT INTO ai_job_requests VALUES (?, ?, ?, ?, ?)",
            (project, key, case_id, force, job),
        )

    @staticmethod
    def _get(conn: Connection, job: str, project: str | None = None) -> Row | None:
        return conn.execute(
            "SELECT * FROM ai_jobs WHERE id=? AND (? IS NULL OR project_id=?)",
            (job, project, project),
        ).fetchone()

    def request(
        self,
        project: str,
        actor: str,
        case_id: str,
        key: str,
        force: bool,
        operation: str = "case_analysis",
    ) -> dict:
        with self.database.transaction(write=True) as repo:
            return self.enqueue(
                repo.connection,
                project,
                actor,
                case_id,
                key=key,
                force=force,
                operation=operation,
            )

    def request_result_review(
        self,
        project: str,
        actor: str,
        result: str,
        expected: int,
        key: str,
        token: str | None,
    ) -> dict:
        from backend.services.auth import unauthenticated, user_for_session
        from backend.services.planning import _require_working_task
        from backend.services.task_results import revision_for

        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
            governance_policy.require_preparation(conn, project, actor)
            replay = conn.execute(
                """SELECT revision_id,expected_version,actor_id,job_id
                   FROM critical_review_requests WHERE project_id=? AND request_key=?""",
                (project, key),
            ).fetchone()
            if replay:
                if replay[:3] != (result, expected, actor):
                    raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
                conn.row_factory = Row
                return job_view(conn, self._get(conn, replay[3], project), self.settings)
            revision = revision_for(conn, project, result)
            task = _require_working_task(conn, project, revision["task_id"])
            if task["version"] != expected:
                raise DomainError("version_conflict", "Обновите версию задачи.")
            if task["execution"]["work_status"] != "review":
                raise DomainError("invalid_transition", "Редакция должна быть на проверке.")
            view = self.enqueue(
                conn, project, actor, "", operation="result_review", result_id=result
            )
            conn.execute(
                """INSERT INTO critical_review_requests
                   (project_id,request_key,revision_id,expected_version,actor_id,job_id)
                   VALUES (?,?,?,?,?,?)""",
                (project, key, result, expected, actor, view["id"]),
            )
            return view

    def _dialogue_view(self, conn: Connection, row: Row, link: Row) -> dict:
        state = row["state"]
        error = row["error_code"]
        if not external_processing.current_receipt(conn, row["id"]):
            state, error = "stale", "context_changed"
        if state in ACTIVE:
            if not fresh(conn, row, self.settings):
                state, error = "stale", "context_changed"
            elif not self.offline_dialogue or not self.settings.case_ai_available():
                state, error = "failed", "ai_unavailable"
        response_id = link["response_id"]
        if response_id is not None:
            if _group_period(json.loads(row["input"])):
                from backend.services import discussions

                _, period = discussions._access(
                    conn, row["project_id"], link["thread_id"], link["member_id"]
                )
                visible = discussion_dialogue.accessible_message(
                    conn, link["thread_id"], period, response_id
                )
            else:
                from backend.services import conversations

                access = conversations._access(
                    conn, row["project_id"], row["actor_id"], link["thread_id"]
                )
                visible = conversations.message_is_visible(conn, access, response_id)
            if not visible:
                response_id = None
                state, error = "stale", "context_changed"
        return {
            "id": row["id"],
            "state": state,
            "source_id": link["source_id"],
            "response_id": response_id,
            "error_code": public_error(error) if state in ("failed", "stale") else None,
        }

    def request_dialogue(
        self,
        conn: Connection,
        project: str,
        actor: str,
        thread: str,
        source: str,
        key: str,
        guide: dict | None = None,
        *,
        group_period: str | None = None,
    ) -> dict:
        conn.row_factory = Row
        if project_archived(conn, project) or (
            (guide or group_period) and project_completed(conn, project)
        ):
            raise DomainError("project_completed", "Рабочий этап проекта завершён.")
        table = "discussion_answer_jobs" if group_period is not None else "chat_answer_jobs"
        now = self.clock()
        if guide and guide["purpose"] == "defense_review":
            # A committed review advanced the turn. Replay a genuine request before
            # evaluating the new question, without bypassing the current thread ACL.
            replay = conn.execute(
                """SELECT j.id,j.input,l.source_id FROM chat_answer_jobs l
                   JOIN ai_jobs j ON j.id=l.job_id WHERE j.project_id=? AND j.actor_id=?
                     AND l.thread_id=? AND l.request_key=?""",
                (project, actor, thread, key),
            ).fetchone()
            if replay:
                previous = self.dialogue_state(conn, project, actor, thread, replay["id"])
                if (
                    replay["source_id"] != source
                    or json.loads(replay["input"]).get("guide") != guide
                ):
                    raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
                return previous
        versions, _ = _dialogue_projection(
            conn, project, actor, thread, source, guide, group_period, requested_at=now
        )
        member = versions["member_id"]
        link = conn.execute(
            f"SELECT * FROM {table} WHERE thread_id=? AND member_id=? AND request_key=?",
            (thread, member, key),
        ).fetchone()
        if link:
            existing_job = self._get(conn, link["job_id"], project)
            if (
                link["source_id"] != source
                or json.loads(existing_job["input"]).get("guide") != guide
                or _group_period(json.loads(existing_job["input"])) != group_period
            ):
                raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
            return self._dialogue_view(conn, existing_job, link)
        if conn.execute(
            f"SELECT 1 FROM {table} WHERE thread_id=? AND source_id=?", (thread, source)
        ).fetchone():
            raise DomainError("answer_already_requested", "Ответ на это сообщение уже запрошен.")
        job = self.queue_dialogue(conn, project, actor, versions, now)
        conn.execute(
            f"""INSERT INTO {table}
               (job_id,project_id,thread_id,source_id,member_id,request_key)
               VALUES (?,?,?,?,?,?)""",
            (job, project, thread, source, member, key),
        )
        return self.dialogue_state(
            conn, project, actor, thread, job, group=group_period is not None
        )

    def queue_dialogue(
        self, conn: Connection, project: str, actor: str, versions: dict, now: float
    ) -> str:
        """Reserve capacity for an already authorized chat or scoped mentor projection."""
        state, error = "queued", None
        if not self.offline_dialogue or not self.settings.case_ai_available():
            state, error = "failed", "ai_unavailable"
        elif (
            conn.execute(
                """SELECT COUNT(*) FROM ai_jobs WHERE operation='conversation' AND actor_id=?
               AND state IN ('queued','running')""",
                (actor,),
            ).fetchone()[0]
            >= self.settings.hako_queue_limit
        ):
            raise DomainError("ai_unavailable", "Интеллектуальная помощь сейчас недоступна.", 503)
        job = str(uuid4())
        payload = encode(_versioned_input(versions, "conversation", self.settings))
        conn.execute(
            """INSERT INTO ai_jobs(id,project_id,actor_id,operation,state,input,fingerprint,
                max_attempts,created_at,next_attempt_at,finished_at,error_code)
               VALUES (?,?,?,'conversation',?,?,?,?,?,?,?,?)""",
            (
                job,
                project,
                actor,
                state,
                payload,
                hashlib.sha256(payload.encode()).hexdigest(),
                self.settings.hako_max_attempts,
                now,
                now,
                now if error else None,
                error,
            ),
        )
        return job

    def dialogue_state(
        self,
        conn: Connection,
        project: str,
        actor: str,
        thread: str,
        job: str,
        *,
        cancel: bool = False,
        group: bool = False,
    ) -> dict:
        from backend.services import conversations, discussions

        conn.row_factory = Row
        if group:
            member, _, _ = discussions._actor(conn, project, actor)
            _, period = discussions._access(conn, project, thread, member)
            link = conn.execute(
                """SELECT l.* FROM discussion_answer_jobs l
                   JOIN ai_jobs j ON j.id=l.job_id WHERE l.job_id=? AND l.project_id=?
                     AND l.thread_id=? AND l.member_id=?
                     AND json_extract(j.input,'$.group_basis.period_id')=?""",
                (job, project, thread, member, period["id"]),
            ).fetchone()
            if link and not discussion_dialogue.accessible_message(
                conn, thread, period, link["source_id"]
            ):
                link = None
        else:
            access = conversations._access(conn, project, actor, thread)
            link = conn.execute(
                """SELECT l.* FROM chat_answer_jobs l
                   JOIN chat_messages m ON m.thread_id=l.thread_id AND m.id=l.source_id
                   WHERE l.job_id=? AND l.project_id=? AND l.thread_id=? AND l.member_id=?
                     AND m.sequence>?""",
                (job, project, thread, str(access.member.membership_id), access.floor),
            ).fetchone()
        row = self._get(conn, job, project)
        if link is None or row is None or row["actor_id"] != actor:
            raise not_found("Задание")
        if cancel:
            if row["state"] in ACTIVE:
                self._end(conn, job, "canceled", None, self.clock())
                row = self._get(conn, job, project)
            elif row["state"] != "canceled":
                raise DomainError("job_not_active", "Задание уже завершено.")
        return self._dialogue_view(conn, row, link)

    def list(self, project: str, limit: int, offset: int) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            conn.row_factory = Row
            collection = conn.execute(
                """SELECT * FROM ai_jobs WHERE project_id=? AND operation<>'conversation'
                   ORDER BY rowid DESC""",
                (project,),
            )
            page = islice(
                (row for row in collection if visible_job(conn, row)), offset, offset + limit
            )
            return [job_view(conn, row, self.settings) for row in page]

    def get(self, project: str, job: str) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            conn.row_factory = Row
            row = self._get(conn, job, project)
            if row is None or not visible_job(conn, row):
                raise not_found("Задание")
            return job_view(conn, row, self.settings)

    def cancel(self, project: str, job: str) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            row = self._get(conn, job, project)
            if row is None or not visible_job(conn, row):
                raise not_found("Задание")
            if scope := project_scope.get():
                governance_policy.require_preparation(conn, project, scope[1])
                if scope[2] != "teamlead" and scope[1] != row["actor_id"]:
                    raise DomainError("forbidden", "Чужое задание отменить нельзя.", 403)
            if row["state"] in ACTIVE:
                self._end(conn, job, "canceled", None, self.clock())
            elif row["state"] != "canceled":
                raise DomainError("job_not_active", "Задание уже завершено.")
            return job_view(conn, self._get(conn, job), self.settings)

    @staticmethod
    def _end(conn: Connection, job: str, state: str, error: str | None, now: float) -> None:
        conn.execute(
            """UPDATE ai_jobs SET state=?, error_code=?, finished_at=?,
               lease_until=NULL, attempt_token=NULL WHERE id=?""",
            (state, error, now, job),
        )

    def _recover(self, conn: Connection, now: float) -> None:
        for j in conn.execute(
            "SELECT * FROM ai_jobs WHERE state='running' AND lease_until<=?",
            (now,),
        ).fetchall():
            attempted = conn.execute(
                "SELECT 1 FROM ai_usage WHERE job_id=? AND attempt_token=? "
                "AND outcome IS NOT 'not_sent' LIMIT 1",
                (j["id"], j["attempt_token"]),
            ).fetchone()
            conn.execute(
                """UPDATE ai_usage SET completed_at=?,outcome='unknown'
                   WHERE job_id=? AND attempt_token=? AND outcome='handoff_started'
                     AND completed_at IS NULL""",
                (now, j["id"], j["attempt_token"]),
            )
            if not fresh(conn, j, self.settings):
                self._end(conn, j["id"], "stale", "context_changed", now)
            elif attempted or j["attempts"] >= j["max_attempts"]:
                code = "lease_interrupted_unknown" if attempted else "attempts_exhausted"
                self._end(conn, j["id"], "failed", code, now)
            else:
                self._retry(conn, j, "lease_expired", now)

    @staticmethod
    def _retry(conn: Connection, job: Row, error: str, now: float) -> None:
        delay = 2 ** job["attempts"]
        conn.execute(
            """UPDATE ai_jobs SET state='queued', next_attempt_at=?, error_code=?,
               lease_until=NULL, attempt_token=NULL WHERE id=?""",
            (now + delay, error, job["id"]),
        )

    def _budget_available(self, conn: Connection, job: Row, now: float) -> bool:
        limit = self.settings.hako_daily_requests
        used = daily_reserved_calls(conn, now)
        if used >= limit:
            return False
        schema = conn.execute("PRAGMA user_version").fetchone()[0]
        day = int(now) // 86400 * 86400
        project, actor = job["project_id"], job["actor_id"]
        scopes = []
        actor_defense = 0
        if schema >= 33:
            if self.settings.hako_project_daily_requests is not None:
                project_used, _ = _scoped_usage(conn, "charged_project_id", project, day)
                scopes.append((self.settings.hako_project_daily_requests, project_used, "project"))
            if self.settings.hako_actor_daily_requests is not None:
                actor_used, actor_defense = _scoped_usage(conn, "charged_actor_id", actor, day)
                scopes.append((self.settings.hako_actor_daily_requests, actor_used, "actor"))
        if any(count >= ceiling for ceiling, count, _ in scopes):
            return False
        if limit <= 1:
            return True

        unfinished = ""
        if schema >= 29:
            unfinished = """AND NOT EXISTS (
                SELECT 1 FROM project_outcomes o WHERE o.project_id=p.id
            )"""
        due = conn.execute(
            f"""SELECT p.id,count(*) AS participants, max(m.user_id=?) AS actor_participates
               FROM projects p JOIN project_memberships m ON m.project_id=p.id
               WHERE m.state='active' AND m.role IN ('member','teamlead')
                 AND unixepoch(json_extract(p.data,'$.event.defense_at')) BETWEEN ? AND ?
                 AND EXISTS (SELECT 1 FROM plan_versions v
                             WHERE v.project_id=p.id AND v.state='approved')
                 {unfinished} GROUP BY p.id""",
            (actor, now, now + DEFENSE_HORIZON_SECONDS),
        ).fetchall()
        if not due:
            return True
        if schema >= 33:
            counts = conn.execute(
                """SELECT charged_project_id,count(*) FROM ai_usage
                   WHERE reserved_at>=? AND outcome IS NOT 'not_sent' AND charged_defense=1
                   GROUP BY charged_project_id""",
                (day,),
            )
        else:
            counts = conn.execute(
                f"""SELECT j.project_id,count(*) FROM ai_usage u JOIN ai_jobs j ON j.id=u.job_id
                   WHERE u.reserved_at>=? AND u.outcome IS NOT 'not_sent' AND {DEFENSE_JOB}
                   GROUP BY j.project_id""",
                (day,),
            )
        defense_used = {id_: count for id_, count in counts}
        remaining = {
            id_: max(0, participants - defense_used.get(id_, 0)) for id_, participants, _ in due
        }
        defense = _defense_job(job) and project in remaining
        if defense and remaining[project]:
            return True
        budgets = [(limit, used, sum(remaining.values()))]
        for ceiling, count, scope in scopes:
            if defense:
                requested = 0
            elif scope == "project":
                requested = remaining.get(project, 0)
            else:
                requested = int(
                    not actor_defense and any(participates for _, _, participates in due)
                )
            budgets.append((ceiling, count, requested))
        return all(
            count < ceiling - min(requested, ceiling - 1) for ceiling, count, requested in budgets
        )

    def claim(self, *, dialogue: bool = False) -> tuple[str, str] | None:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            now = self.clock()
            self._recover(conn, now)
            if not self.settings.case_ai_available():
                return None
            busy = conn.execute(
                """SELECT (SELECT count(*) FROM ai_jobs WHERE state='running') +
                   (SELECT count(*) FROM ai_usage u LEFT JOIN ai_jobs j
                    ON j.id=u.job_id AND j.state='running' AND j.attempt_token=u.attempt_token
                    WHERE j.id IS NULL AND u.completed_at IS NULL AND u.reserved_at>?)""",
                (now - self.timeout - 5,),
            ).fetchone()[0]
            if busy >= self.settings.hako_concurrency:
                return None
            schema = conn.execute("PRAGMA user_version").fetchone()[0]
            joins = ""
            order = "j.next_attempt_at,j.rowid"
            if schema >= 25:
                joins = "LEFT JOIN hako_queue_turns t ON t.project_id=j.project_id"
                order = "coalesce(t.position,0)," + order
            if schema >= 26:
                joins += """ LEFT JOIN hako_actor_turns a
                               ON a.project_id=j.project_id AND a.actor_id=j.actor_id
                             JOIN projects p ON p.id=j.project_id"""
                order = f"""coalesce(t.position,0),
                    CASE WHEN j.next_attempt_at<=:aged THEN 0
                         WHEN j.operation='result_review' THEN 1
                         WHEN {DEFENSE_JOB} AND
                           unixepoch(json_extract(p.data,'$.event.defense_at'))
                           BETWEEN :now AND :defense_horizon THEN 2
                         WHEN j.operation<>'conversation' OR {DEFENSE_JOB} THEN 3
                         WHEN json_extract(j.input,'$.guide.mode')='practice' THEN 5
                         WHEN json_type(j.input,'$.guide')='object' THEN 4
                         ELSE 6 END,
                    coalesce(a.position,0),j.next_attempt_at,j.rowid"""
            candidates = conn.execute(
                f"""SELECT j.* FROM ai_jobs j {joins}
                    WHERE j.state='queued' AND j.next_attempt_at<=:now
                      AND (:dialogue OR j.operation<>'conversation')
                    ORDER BY {order} LIMIT 20""",
                {
                    "now": now,
                    "dialogue": dialogue and self.offline_dialogue,
                    "aged": now - PRIORITY_MAX_WAIT_SECONDS,
                    "defense_horizon": now + DEFENSE_HORIZON_SECONDS,
                },
            ).fetchall()
            for row in candidates:
                if not fresh(conn, row, self.settings):
                    self._end(conn, row["id"], "stale", "context_changed", now)
                    continue
                token = str(uuid4())
                conn.execute(
                    """UPDATE ai_jobs SET state='running', attempts=attempts+1,
                       started_at=coalesce(started_at,?), lease_until=?, attempt_token=?,
                       error_code=NULL
                       WHERE id=?""",
                    (now, now + self.lease_seconds, token, row["id"]),
                )
                if schema >= 25:
                    conn.execute(
                        """INSERT INTO hako_queue_turns VALUES (
                           ?, (SELECT coalesce(max(position),0)+1 FROM hako_queue_turns))
                           ON CONFLICT(project_id) DO UPDATE SET position=excluded.position""",
                        (row["project_id"],),
                    )
                if schema >= 26:
                    conn.execute(
                        """INSERT INTO hako_actor_turns VALUES (
                           ?, ?, (SELECT coalesce(max(position),0)+1 FROM hako_actor_turns
                                  WHERE project_id=?))
                           ON CONFLICT(project_id,actor_id)
                           DO UPDATE SET position=excluded.position""",
                        (row["project_id"], row["actor_id"], row["project_id"]),
                    )
                return row["id"], token
            return None

    def _live(self, conn: Connection, job: str, token: str, now: float) -> Row | None:
        row = self._get(conn, job)
        if (
            row is None
            or row["state"] != "running"
            or row["attempt_token"] != token
            or (row["lease_until"] <= now)
        ):
            return None
        if not fresh(conn, row, self.settings):
            self._end(conn, job, "stale", "context_changed", now)
            return None
        return row

    @staticmethod
    def _project_context(conn: Connection, row: Row, as_of: datetime) -> tuple[str, dict]:
        project, actor, operation = row["project_id"], row["actor_id"], row["operation"]
        versions = json.loads(row["input"])
        if operation == "conversation":
            if "mentor_overview" in versions:
                from backend.services import mentor_overview

                return mentor_overview.context(conn, row)
            _, text = _dialogue_projection(
                conn,
                project,
                actor,
                versions["thread_id"],
                versions["source_id"],
                versions.get("guide"),
                _group_period(versions),
                requested_at=row["created_at"],
            )
            return text, json.loads(text)
        if operation == "result_review":
            built = input_for(conn, project, versions["result_id"], actor)
            if built:
                return prompt_context(built[1])
        elif operation != "case_analysis":
            return build_launch_context(conn, project, operation, versions, as_of)
        else:
            source = _current_case(conn, project, row["case_version_id"])
            if source:
                case = _case(source, details=True)
                return make_context(project, case), case
        raise DomainError("context_changed", "Основания анализа изменились.")

    def context(self, job: str, token: str, *, external: bool = False) -> PreparedContext | None:
        with self.database.transaction() as repo:
            conn = repo.connection
            conn.row_factory = Row
            row = self._get(conn, job)
            if (
                row is None
                or row["state"] != "running"
                or row["attempt_token"] != token
                or row["lease_until"] <= self.clock()
            ):
                return None
            if not fresh(conn, row, self.settings):
                raise DomainError("context_changed", "Основания анализа изменились.")
            as_of = self.planning_clock()
            scoped = external and row["operation"] in external_processing.PURPOSES
            if scoped:
                projection = external_projection.build(conn, row, as_of)
                text, validation = projection.text, projection.validation
            else:
                text, validation = self._project_context(conn, row, as_of)
            check_material(json.loads(text))
            prepared = PreparedContext(
                row["project_id"],
                row["actor_id"],
                row["operation"],
                as_of,
                text,
                validation,
                self._dialogue_source(row),
                job,
                token,
                self.clock,
                scoped,
            )
            if (scoped or row["operation"] in ("case_analysis", "conversation")) and conn.execute(
                "PRAGMA user_version"
            ).fetchone()[0] >= 42:
                grant = external_processing.evidence(conn, prepared)
                if grant is not None:
                    return replace(prepared, pinned_grant=external_processing.seal(grant))
            return prepared

    @staticmethod
    def _dialogue_source(row) -> tuple[str, str] | None:
        if row["operation"] != "conversation":
            return None
        payload = json.loads(row["input"])
        if _group_period(payload) or "mentor_overview" in payload:
            return None
        return payload["thread_id"], payload["source_id"]

    def _matches_projection(self, conn: Connection, row: Row, prepared: PreparedContext) -> bool:
        if (row["project_id"], row["actor_id"], row["operation"]) != (
            prepared.project_id,
            prepared.actor_id,
            prepared.operation,
        ) or self._dialogue_source(row) != prepared.dialogue_source:
            return False
        try:
            if prepared.job_id != row["id"] or prepared.token != row["attempt_token"]:
                return False
            if prepared.scoped:
                projected = external_projection.build(conn, row, prepared.as_of).text
            else:
                projected, _ = self._project_context(conn, row, prepared.as_of)
        except (DomainError, KeyError, TypeError, ValueError):
            return False
        return projected == prepared.text

    def authorize_dispatch(
        self,
        job: str,
        token: str,
        call: str,
        prepared: PreparedContext,
        *,
        repair: bool,
        local: bool = False,
        external_admission: Callable[[Connection, PreparedContext], bool] | None = None,
    ) -> bool:
        """Consume a reservation's single local send authorization in a short transaction."""
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            purpose = "repair" if repair else "generate"
            eligible = conn.execute(
                """SELECT job_id FROM ai_usage WHERE id=? AND (job_id=? OR job_id IS NULL)
                   AND attempt_token=? AND purpose=?
                   AND outcome IS NULL AND completed_at IS NULL""",
                (call, job, token, purpose),
            ).fetchone()
            if eligible is None:
                return False
            now = self.clock()
            row = self._live(conn, job, token, now) if eligible["job_id"] is not None else None
            if row is not None and not self.settings.case_ai_available():
                self._end(conn, job, "failed", "ai_disabled", now)
                row = None
            if row is not None and not self._matches_projection(conn, row, prepared):
                self._end(conn, job, "stale", "context_changed", now)
                row = None
            if (
                row is not None
                and local
                and (prepared.scoped or external_processing.binding(conn, job))
            ):
                self._end(conn, job, "stale", "context_changed", now)
                row = None
            if row is not None and not local and "mentor_overview" in json.loads(row["input"]):
                self._end(conn, job, "failed", "ai_unavailable", now)
                row = None
            if row is not None and not local:
                try:
                    # The callback can veto a positive local decision. It cannot
                    # invent rights over a group, another author, or a revision.
                    group = _group_period(json.loads(row["input"]))
                    grant = external_processing.evidence(conn, prepared)
                    admitted = (
                        external_admission is not None
                        and (not group or grant is not None)
                        and external_admission(conn, prepared) is True
                    )
                    admitted = admitted and external_processing.matches(
                        conn, prepared, grant, save=True
                    )
                except Exception:
                    admitted = False
                if not admitted:
                    self._end(conn, job, "failed", "ai_unavailable", now)
                    row = None
            now = self.clock()
            if row is None or row["lease_until"] <= now:
                conn.execute(
                    "UPDATE ai_usage SET completed_at=?, outcome='not_sent' WHERE id=?",
                    (now, call),
                )
                return False
            conn.execute("UPDATE ai_usage SET outcome='dispatch_authorized' WHERE id=?", (call,))
            return True

    def _handoff_current(self, conn: Connection, prepared: PreparedContext) -> bool:
        if not self.settings.case_ai_available() or not prepared.job_id:
            return False
        row = self._get(conn, prepared.job_id)
        return bool(
            row
            and row["state"] == "running"
            and row["attempt_token"] == prepared.token
            and row["lease_until"] > self.clock()
            and fresh(conn, row, self.settings)
            and external_processing.matches(
                conn, prepared, external_processing.evidence(conn, prepared)
            )
            and row["lease_until"] > self.clock()
        )

    def begin_handoff(self, call: str, prepared: PreparedContext) -> bool:
        """Order revocation and one final local permit. Never hold the lock over a send."""
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            usage = conn.execute(
                """SELECT job_id FROM ai_usage WHERE id=? AND attempt_token=?
                   AND (job_id=? OR job_id IS NULL) AND completed_at IS NULL
                   AND outcome='dispatch_authorized'""",
                (call, prepared.token, prepared.job_id),
            ).fetchone()
            if not usage:
                return False
            if usage[0] and self._handoff_current(conn, prepared):
                conn.execute("UPDATE ai_usage SET outcome='handoff_started' WHERE id=?", (call,))
                return True
            # This reservation is still unconsumed. A concurrent cancellation,
            # removal or authority change won the race before provider entry.
            now = self.clock()
            conn.execute(
                "UPDATE ai_usage SET completed_at=?,outcome='not_sent' WHERE id=?", (now, call)
            )
            if usage[0]:
                row = self._get(conn, usage[0])
                if row and row["state"] == "running" and row["attempt_token"] == prepared.token:
                    self._end(conn, row["id"], "stale", "context_changed", now)
            return False

    def handoff_current(self, prepared: PreparedContext) -> bool:
        """Cooperative cancellation signal for work already handed to the adapter."""
        with self.database.transaction() as repo:
            repo.connection.row_factory = Row
            return self._handoff_current(repo.connection, prepared)

    def reserve(
        self, job: str, token: str, repair: bool, *, prepared: PreparedContext | None = None
    ) -> str | None:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            now = self.clock()
            row = self._live(conn, job, token, now)
            if row is None:
                return None
            if not self.settings.case_ai_available():
                self._end(conn, job, "failed", "ai_disabled", now)
                return None
            purpose = "repair" if repair else "generate"
            if repair and row["repair_used"]:
                return None
            if conn.execute(
                "SELECT 1 FROM ai_usage WHERE job_id=? AND attempt_token=? AND purpose=?",
                (job, token, purpose),
            ).fetchone():
                return None
            if not self._budget_available(conn, row, now):
                if repair and prepared is not None:
                    if not self._matches_projection(
                        conn, row, prepared
                    ) or not external_processing.current_receipt(conn, job):
                        self._end(conn, job, "stale", "context_changed", self.clock())
                        return None
                    now = self.clock()
                    if row["lease_until"] <= now:
                        return None
                    if row["operation"] != "conversation":
                        self._proposal(conn, row, None, ["ai_budget_exhausted"], now)
                self._end(conn, job, "failed", "ai_budget_exhausted", now)
                return None
            call_id = str(uuid4())
            reservation = (call_id, job, token, purpose, now, row["operation"] == "conversation")
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 33:
                conn.execute(
                    """INSERT INTO ai_usage
                       (id,job_id,attempt_token,purpose,reserved_at,conversation,
                        charged_project_id,charged_actor_id,charged_defense)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (*reservation, row["project_id"], row["actor_id"], _defense_job(row)),
                )
            else:
                conn.execute(
                    """INSERT INTO ai_usage
                       (id,job_id,attempt_token,purpose,reserved_at,conversation)
                       VALUES (?,?,?,?,?,?)""",
                    reservation,
                )
            if repair:
                conn.execute("UPDATE ai_jobs SET repair_used=1 WHERE id=?", (job,))
            return call_id

    def usage(self, call_id: str, reply: AnalysisReply | None, outcome: str) -> None:
        counts = (
            (reply.prompt_tokens, reply.completion_tokens, reply.total_tokens)
            if reply
            else (None, None, None)
        )
        with self.database.transaction(write=True) as repo:
            repo.connection.execute(
                """UPDATE ai_usage SET completed_at=?, outcome=?, prompt_tokens=?,
                   completion_tokens=?, total_tokens=? WHERE id=? AND completed_at IS NULL""",
                (self.clock(), outcome, *counts, call_id),
            )

    @staticmethod
    def _proposal(
        conn: Connection, row: Row, result: dict | None, notes: list[str], now: float
    ) -> None:
        conn.execute(
            """INSERT INTO ai_proposals (id, project_id, job_id, validation_status, result,
                   notices, provenance, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(uuid4()),
                row["project_id"],
                row["id"],
                "valid" if result is not None else "invalid",
                encode(result) if result is not None else None,
                encode(notes),
                encode({"provider": "gigachat", "versions": json.loads(row["input"])}),
                now,
            ),
        )

    def complete(
        self,
        job: str,
        token: str,
        *,
        error: str | None = None,
        result: dict | None = None,
        notes: list[str] | None = None,
        retry: bool = False,
        prepared: PreparedContext | None = None,
        external_admission: Callable[[Connection, PreparedContext], bool] | None = None,
    ) -> bool:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.row_factory = Row
            now = self.clock()
            row = self._live(conn, job, token, now)
            if row is None:
                return False
            if prepared is not None and not self._matches_projection(conn, row, prepared):
                self._end(conn, job, "stale", "context_changed", now)
                return False
            if prepared is not None and external_admission is not None:
                try:
                    admitted = external_admission(conn, prepared) is True
                except Exception:
                    admitted = False
                if not admitted:
                    self._end(conn, job, "stale", "context_changed", now)
                    return False
            needs_receipt = (
                external_processing.binding(conn, job) is not None
                or external_admission is not None
                or (prepared is not None and prepared.scoped and result is not None)
            )
            if needs_receipt and (
                prepared is None
                or not external_processing.matches(
                    conn, prepared, external_processing.evidence(conn, prepared)
                )
            ):
                self._end(conn, job, "stale", "context_changed", now)
                return False
            if row["lease_until"] <= self.clock():
                return False
            if retry and error in RETRYABLE and row["attempts"] < row["max_attempts"]:
                self._retry(conn, row, error, now)
            elif error:
                if notes and row["operation"] != "conversation":
                    self._proposal(conn, row, None, notes, now)
                self._end(conn, job, "failed", error, now)
            else:
                if row["operation"] == "conversation":
                    if result is None or prepared is None:
                        return False
                    payload = json.loads(row["input"])
                    if "mentor_overview" in payload:
                        from backend.services import mentor_overview

                        mentor_overview.publish(conn, row, result)
                    elif _group_period(payload):
                        discussion_dialogue.publish_answer(conn, row, result, now)
                    else:
                        hako_dialogue.publish_answer(conn, row, result, now)
                else:
                    self._proposal(conn, row, result, notes or [], now)
                self._end(conn, job, "succeeded", None, now)
            return True
