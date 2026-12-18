"""Deterministic mini-dialogues in the pre-existing personal chat."""

import hashlib
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import UUID, uuid4

from backend.ai.hako_conversation import ThreadKind
from backend.database.defense import project_completed
from backend.database.store import encode
from backend.services import conversations, sync_publish
from backend.services.errors import DomainError, not_found

SCENARIOS = {
    "defense_format": (
        "Как пройдёт защита? Ответьте своими словами. Возможны выступление каждого, "
        "один или несколько выступающих. Можно попросить помочь с выбором. "
        "Сверьте регламент и время. В команду попадёт только отдельно согласованное решение."
    ),
    "task_follow_up": "Что сейчас мешает продвижению по этой задаче?",
    "diagnostic_retry": (
        "Несколько проверок не дали решения. Что уже удалось исключить? "
        "Сопоставьте ожидаемый результат и фактическое наблюдение или попросите помощи."
    ),
    "work_blocker": (
        "По задаче зафиксировано препятствие. Что уже проверено и какой шаг ещё доступен? "
        "Можно запросить помощь, отложить вопрос или отказаться."
    ),
    "critical_blocker": (
        "В критической задаче зарегистрировано препятствие. Укажите последнее "
        "воспроизводимое наблюдение и нужную помощь."
    ),
    "optional_practice": (
        "Какое направление вы хотели бы попробовать? Сначала сверим основную работу. "
        "Для обращения к специалисту и согласования упражнения нужен отдельный выбор."
    ),
}
OPEN = ("pending", "snoozed")
# Shortcuts are private answers, never a project decision, permission or work transition.
OPTIONS = {
    "defense_format": {
        "each": "Каждый представит свою часть.",
        "single": "Предлагаю одного выступающего.",
        "several": "Предлагаю нескольких выступающих.",
        "help": "Помоги выбрать формат защиты.",
    },
    "task_follow_up": {"help": "Нужна помощь по этой задаче.", "clear": "Сейчас препятствий нет."},
    "critical_blocker": {"help": "Нужна помощь с критическим препятствием."},
    "work_blocker": {"help": "Нужна помощь с препятствием."},
    "diagnostic_retry": {"help": "Помоги выбрать следующую проверку."},
}


def option_text(scenario: str, option_id: str) -> str:
    text = OPTIONS.get(scenario, {}).get(option_id)
    if not text:
        raise DomainError("invalid_mini_option", "Выберите вариант из этого вопроса.", 422)
    return text


def _notify(conn: Connection, scope: conversations.ChatAccess, now: datetime) -> None:
    sync_publish.publish(
        conn,
        str(scope.member.project_id),
        sync_publish.personal(str(scope.member.membership_id)),
        "chat_changed",
        None,
        None,
        None,
        str(uuid4()),
        now.isoformat(),
    )


def _question(conn: Connection, scope: conversations.ChatAccess, question_id: str) -> Row | None:
    conn.row_factory = Row
    return conn.execute(
        """SELECT q.* FROM chat_mini_questions q
           JOIN chat_messages m ON m.thread_id=q.thread_id AND m.id=q.question_id
           WHERE q.thread_id=? AND q.member_id=? AND q.membership_epoch=? AND m.sequence>?
             AND q.question_id=?""",
        (scope.thread_id, str(scope.member.membership_id), scope.epoch, scope.floor, question_id),
    ).fetchone()


def _has_current_source(conn: Connection, scope: conversations.ChatAccess, question: Row) -> bool:
    if project_completed(conn, question["project_id"]):
        return False
    try:
        source = conversations._task(conn, scope, UUID(question["task_id"]))
    except DomainError:
        return False
    if question["scenario"] == "defense_format":
        from backend.services import defense_format

        return defense_format.question_current(conn, question, int(datetime.now(UTC).timestamp()))
    if "source_blocker_id" in question.keys() and question["source_blocker_id"]:
        if (
            conn.execute("PRAGMA user_version").fetchone()[0] >= 37
            and conn.execute(
                "SELECT 1 FROM work_support WHERE question_id=? AND closed_at IS NOT NULL",
                (question["question_id"],),
            ).fetchone()
        ):
            return False
        return _active_blocker(
            conn,
            question["project_id"],
            question["task_id"],
            question["member_id"],
            question["source_blocker_id"],
        )
    if (
        question["scenario"] == "critical_blocker"
        and conn.execute(
            """SELECT 1 FROM task_blockers WHERE project_id=? AND task_id=?
           AND resolved_at IS NULL LIMIT 1""",
            (question["project_id"], question["task_id"]),
        ).fetchone()
        is None
    ):
        return False
    return source.version == question["source_version"]


def _view(conn: Connection, scope: conversations.ChatAccess, row: Row) -> dict:
    item = {
        key: row[key]
        for key in (
            "question_id",
            "thread_id",
            "task_id",
            "scenario",
            "state",
            "version",
            "read_at",
            "snooze_until",
            "answer_id",
        )
    }
    if item["state"] in OPEN and not _has_current_source(conn, scope, row):
        item["state"] = "stale"
    item["allowed_actions"] = ["read"] if row["read_at"] is None else []
    item["options"] = []
    if item["state"] in OPEN:
        item["allowed_actions"].extend(
            ["answer", "snooze" if item["state"] == "pending" else "resume", "refuse", "cancel"]
        )
        item["options"] = [
            {"option_id": option, "text": text}
            for option, text in OPTIONS.get(row["scenario"], {}).items()
        ]
    return item


def _active_blocker(conn, project, task, member, blocker):
    return (
        conn.execute(
            """SELECT 1 FROM task_blockers b JOIN tasks t ON t.id=b.task_id
           JOIN task_assignments a ON a.task_id=b.task_id AND a.project_id=b.project_id
           WHERE b.id=? AND b.project_id=? AND b.task_id=? AND b.resolved_at IS NULL
             AND a.membership_id=? AND a.ended=0
             AND json_extract(t.data,'$.status') NOT IN ('done','canceled')""",
            (blocker, project, task, member),
        ).fetchone()
        is not None
    )


def open_for_task(
    conn: Connection,
    project: str,
    actor: str,
    task_id: UUID,
    expected_source_version: int,
    *,
    scenario: str = "task_follow_up",
    now: datetime,
    command_key: str | None = None,
    blocker_id: str | None = None,
    task_version: int | None = None,
) -> dict:
    """Open or reuse a trusted self-only initiative, within the caller's write transaction."""
    if project_completed(conn, project):
        raise DomainError("project_completed", "Рабочий этап проекта завершён.")
    body = SCENARIOS.get(scenario)
    if body is None:
        raise DomainError("unknown_scenario", "Неизвестный сценарий вопроса.", 422)
    conn.row_factory = Row
    _, scope = conversations._spaces(conn, project, actor)
    source = conversations._task(conn, scope, task_id)
    if scenario == "optional_practice":
        from backend.services.work_support import Work

        work = Work(conn, project, int(now.timestamp()))
        member = str(scope.member.membership_id)
        owned = [
            task
            for task in work.tasks.values()
            if task["assignee_membership_id"] == member
            or member in task["additional_assignee_membership_ids"]
        ]
        candidate = next((task for task in owned if task["id"] == str(task_id)), None)
        if candidate is None:
            raise not_found("Задача")
        if any(task["status"] in {"in_progress", "review"} for task in owned):
            raise DomainError("practice_deferred_for_work", "Сначала продолжите рабочую задачу.")
    if source.version != expected_source_version:
        raise DomainError("version_conflict", "Контекст задачи изменился.")
    member = str(scope.member.membership_id)
    if blocker_id and (
        scenario not in {"critical_blocker", "work_blocker", "diagnostic_retry"}
        or task_version is None
        or not _active_blocker(conn, project, str(task_id), member, blocker_id)
    ):
        raise DomainError("context_changed", "Основание вопроса изменилось.")
    dedup = (member, scope.epoch, str(task_id), task_version or source.version, scenario)
    request_key = "\x00open:" + command_key if command_key else None
    digest = hashlib.sha256(encode(dedup).encode()).hexdigest()
    if request_key:
        former = conn.execute(
            """SELECT q.*,a.digest FROM chat_mini_actions a
               JOIN chat_mini_questions q ON q.question_id=a.question_id
               WHERE q.thread_id=? AND q.membership_epoch=? AND a.key=?""",
            (scope.thread_id, scope.epoch, request_key),
        ).fetchone()
        if former:
            if former["digest"] != digest:
                raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
            return _view(conn, scope, former)

    prior = conn.execute(
        """SELECT * FROM chat_mini_questions WHERE
           (member_id,membership_epoch,task_id,source_version,scenario)=(?,?,?,?,?)""",
        dedup,
    ).fetchone()
    if prior is not None:
        if request_key:
            conn.execute(
                "INSERT INTO chat_mini_actions VALUES (?,?,?)",
                (prior["question_id"], request_key, digest),
            )
        return _view(conn, scope, prior)
    sequence = conversations.next_sequence(conn, scope)
    question = str(uuid4())
    conn.execute(
        """INSERT INTO chat_messages
           (id,project_id,thread_id,sequence,author_kind,created_at,body,task_id,history_key)
           VALUES (?,?,?,?,'hako',?,?,?,?)""",
        (
            question,
            project,
            scope.thread_id,
            sequence,
            now.isoformat(),
            body,
            str(task_id),
            uuid4().hex,
        ),
    )
    row = conn.execute(
        """INSERT INTO chat_mini_questions
           (question_id,project_id,thread_id,member_id,membership_epoch,task_id,source_version,
            scenario,state)
           VALUES (?,?,?,?,?,?,?,?,'pending') RETURNING *""",
        (question, project, scope.thread_id, *dedup),
    ).fetchone()
    if blocker_id:
        conn.execute(
            "UPDATE chat_mini_questions SET source_blocker_id=? WHERE question_id=?",
            (blocker_id, question),
        )
        row = _question(conn, scope, question)
    if request_key:
        conn.execute(
            "INSERT INTO chat_mini_actions VALUES (?,?,?)", (question, request_key, digest)
        )
    _notify(conn, scope, now)
    return _view(conn, scope, row)


def get(conn: Connection, project: str, actor: str, question_id: str) -> dict:
    _, scope = conversations._spaces(conn, project, actor)
    question = _question(conn, scope, question_id)
    if question is None:
        raise not_found("Вопрос")
    return _view(conn, scope, question)


def act(
    conn: Connection,
    project: str,
    actor: str,
    question_id: str,
    key: str,
    *,
    action: str,
    expected_version: int,
    now: datetime,
    until: datetime | None = None,
) -> dict:
    _, scope = conversations._spaces(conn, project, actor)
    question = _question(conn, scope, question_id)
    if question is None:
        raise not_found("Вопрос")
    if (action == "snooze") != (until is not None) or (
        until is not None and until.utcoffset() is None
    ):
        raise DomainError("invalid_snooze", "Выберите будущее время.", 422)
    until_value = until.astimezone(UTC).isoformat() if until else None
    digest = hashlib.sha256(encode([action, expected_version, until_value]).encode()).hexdigest()
    prior = conn.execute(
        "SELECT digest FROM chat_mini_actions WHERE question_id=? AND key=?", (question_id, key)
    ).fetchone()
    if prior:
        if prior[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        return _view(conn, scope, question)

    if until is not None and until <= now:
        raise DomainError("invalid_snooze", "Выберите будущее время.", 422)

    current = question["state"]
    if action == "read":
        # Reading the prompt is independent of the version of a decision.
        if question["read_at"] is None:
            conn.execute(
                "UPDATE chat_mini_questions SET read_at=? WHERE question_id=?",
                (now.isoformat(), question_id),
            )
            _notify(conn, scope, now)
    else:
        allowed = {
            "snooze": "snoozed",
            "resume": "pending",
            "refuse": "refused",
            "cancel": "canceled",
        }
        if action not in allowed:
            raise DomainError("invalid_action", "Недопустимое действие.", 422)
        if question["version"] != expected_version or not _has_current_source(
            conn, scope, question
        ):
            raise DomainError("version_conflict", "Состояние вопроса изменилось.")
        expected_state = {"snooze": "pending", "resume": "snoozed"}.get(action)
        if current not in OPEN or (expected_state and current != expected_state):
            raise DomainError("question_not_open", "Действие недоступно для этого вопроса.")
        conn.execute(
            """UPDATE chat_mini_questions
               SET state=?,snooze_until=?,version=version+1 WHERE question_id=? AND version=?""",
            (allowed[action], until_value, question_id, expected_version),
        )
        _notify(conn, scope, now)
    conn.execute("INSERT INTO chat_mini_actions VALUES (?,?,?)", (question_id, key, digest))
    if action != "read":
        _refresh_source(conn, question, now)
    return get(conn, project, actor, question_id)


def _refresh_source(conn: Connection, question: Row, now: datetime) -> None:
    if "source_blocker_id" in question.keys() and question["source_blocker_id"]:
        from backend.services import work_support

        work_support.refresh(conn, question["project_id"], int(now.timestamp()))
    if question["scenario"] == "optional_practice":
        from backend.services import practice

        practice.refresh(conn, question["project_id"], int(now.timestamp()))


def reply_question(conn: Connection, scope: conversations.ChatAccess, reply_to: str) -> Row | None:
    if (
        scope.thread.kind is not ThreadKind.PRIVATE
        or conn.execute("PRAGMA user_version").fetchone()[0] < 19
    ):
        return None
    return _question(conn, scope, reply_to)


def record_reply(
    conn: Connection,
    scope: conversations.ChatAccess,
    question: Row,
    answer_id: str,
    now: datetime,
) -> None:
    if question["state"] not in OPEN or not _has_current_source(conn, scope, question):
        raise DomainError("question_not_open", "Этот вопрос больше не ожидает ответа.")
    conn.execute(
        """UPDATE chat_mini_questions SET state='answered',version=version+1,
           answer_id=?,snooze_until=NULL WHERE question_id=?""",
        (answer_id, question["question_id"]),
    )
    _refresh_source(conn, question, now)


def list_questions(conn: Connection, project: str, actor: str, limit: int, offset: int) -> list:
    _, scope = conversations._spaces(conn, project, actor)
    conn.row_factory = Row
    rows = conn.execute(
        """SELECT q.* FROM chat_mini_questions q
           JOIN chat_messages m ON m.thread_id=q.thread_id AND m.id=q.question_id
           WHERE q.thread_id=? AND q.member_id=? AND q.membership_epoch=? AND m.sequence>?
           ORDER BY m.sequence DESC LIMIT ? OFFSET ?""",
        (scope.thread_id, str(scope.member.membership_id), scope.epoch, scope.floor, limit, offset),
    ).fetchall()
    return [_view(conn, scope, row) for row in rows]
