"""Voluntary practice tied to the current assignment and the existing governance authority."""

import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from time import time
from uuid import uuid4

from backend.ai.hako_context import check_material
from backend.database.store import encode
from backend.services import governance_policy, hako_mini, replanning
from backend.services.addressed import Addressed
from backend.services.errors import DomainError, not_found
from backend.services.work_support import Work, digest, normalized

EXERCISES = {
    "backend": (
        "Опишите вход и проверку локальной функции суммы. На [1, 2] "
        "ожидается 3. Что произойдёт при пустом вводе?"
    ),
    "frontend": (
        "Нарисуйте состояния списка с двумя вымышленными элементами, пустым "
        "списком и ошибкой загрузки."
    ),
    "design": (
        "На бумаге сделайте две компоновки карточки для условных объектов А "
        "и Б. Сравните читаемость."
    ),
    "analysis": (
        "Разделите вымышленное правило «в группе не больше двух мест» на "
        "условия и граничные примеры."
    ),
    "qa": (
        "Проверьте вымышленное правило «вход от 1 до 3» на значениях 0, 1, 3 "
        "и 4. Сопоставьте ожидаемые ответы."
    ),
    "ai": (
        "Разделите три вымышленные фразы про погоду на наблюдения и "
        "гипотезы. Найдите неоднозначность."
    ),
    "presentation": (
        "Объясните вымышленный пример сортировки трёх карточек. Назовите проверку результата."
    ),
}
GENERIC = (
    "Предложите на бумаге два способа упорядочить три условные карточки "
    "А, Б и В. Как проверить результат?"
)
LIMITS = (
    "Работайте отдельно от проекта, только с указанными вымышленными данными. "
    "Не используйте секреты, сторонние зависимости и репозиторий. "
    "Упражнение можно остановить в любой момент. Проверка и перенос в продукт не требуются."
)
TERMINAL = {"declined", "completed", "stopped", "stale", "return_to_work"}
SPECIALIST_ASK = (
    "Есть ли в этом направлении полезная независимая рабочая задача без риска для текущего плана?"
)
PERMISSION_ASK = (
    "Есть ли приоритетная работа у участника? Если её нет, разрешите или "
    "отклоните изолированное упражнение."
)


def _sessions(conn, project, *, current=False, identifier=None, owner=None):
    query = "SELECT * FROM practice_sessions WHERE project_id=?"
    values = [project]
    if current:
        query += " AND closed_at IS NULL"
    if identifier:
        query += " AND id=?"
        values.append(identifier)
    if owner:
        query += " AND member_id=?"
        values.append(owner)
    cur = conn.cursor()
    cur.row_factory = Row
    return cur.execute(query + " ORDER BY rowid DESC", values).fetchall()


def _assigned(task, member):
    return member in {task["assignee_membership_id"], *task["additional_assignee_membership_ids"]}


def _reserved(work, member):
    if not work.plan:
        return False
    reservations = replanning.latest(work.conn, work.project)[1].get(
        "reservations", work.plan["data"]["reservations"]
    )
    return any(
        item["membership_id"] == member
        and datetime.fromisoformat(item["window"]["start"]).timestamp()
        <= work.now
        < datetime.fromisoformat(item["window"]["end"]).timestamp()
        for item in reservations
    )


def _busy(work, member):
    if _reserved(work, member):
        return "reservation", None
    for task in work.tasks.values():
        if task["status"] in {"done", "canceled"}:
            continue
        if task["status"] == "review" and member == task["reviewer_membership_id"]:
            return "review", task["id"]
        if task["priority"] == "critical":
            direction = normalized(task["direction"])
            coverage = {
                m
                for m in work.people
                if work.people[m][1] in {"member", "teamlead"}
                and (
                    direction in work.roles.get(m, set())
                    or direction in work.confirmed.get(m, set())
                )
            }
            if coverage == {member} or (
                _assigned(task, member)
                and not any(m != member and _assigned(task, m) for m in work.people)
            ):
                return "critical_coverage", task["id"]
    return None


def _main_work(work, member, task_id, version):
    task = work.tasks.get(task_id)
    if not task or not _assigned(task, member) or task["assignment_version"] != version:
        return "assignment_changed", None
    if task["status"] not in {"done", "blocked"}:
        return "main_work", task_id
    if task["status"] == "done" and not (task["result"] or {}).get("confirmation_current"):
        return "review", task_id
    if reason := _busy(work, member):
        return reason
    directions = work.roles.get(member, set()) | work.confirmed.get(member, set())
    directions = directions | {
        normalized(t["direction"]) for t in work.tasks.values() if _assigned(t, member)
    }
    for item in work.tasks.values():
        if _assigned(item, member) and item["status"] in {"todo", "in_progress", "review"}:
            return "main_work", item["id"]
        if (
            item["needs_assignment"]
            and item["execution"]["work_status"] in {"todo", "in_progress"}
            and normalized(item["direction"]) in directions
            and all(b["kind"] == "assignment" for b in item["execution"]["blockers"])
        ):
            return "available_work", item["id"]
    return None


def _candidate(work, member, direction):
    return next(
        (
            relation
            for relation in work.candidates(member, direction, practice=True)
            if not _busy(work, relation[0])
            and not any(
                task["status"] == "in_progress" and _assigned(task, relation[0])
                for task in work.tasks.values()
            )
        ),
        None,
    )


def _authority(work):
    scope = work.authority
    if not scope:
        return {}
    if governance_policy.requires_collective(scope, "responsibility"):
        return {
            "mode": "collective",
            "version": scope.version,
            "voters": governance_policy.participants(work.conn, work.project),
        }
    if scope.mode == "delegated":
        grant = work.conn.execute(
            """SELECT id,expires_at FROM governance_delegations
               WHERE project_id=? AND recipient_id=?
               AND membership_epoch=? AND scope='coordinator' AND revoked_at IS NULL
               AND accepted_at IS NOT NULL AND expires_at>? ORDER BY rowid DESC LIMIT 1""",
            (work.project, scope.coordinator, work.people[scope.coordinator][2], work.now),
        ).fetchone()
        if not grant:
            return {}
        return {
            "mode": scope.mode,
            "version": scope.version,
            "person": scope.coordinator,
            "epoch": work.people[scope.coordinator][2],
            "grant": grant[0],
            "until": grant[1],
        }
    return {
        "mode": scope.mode,
        "version": scope.version,
        "person": scope.leader,
        "epoch": work.people[scope.leader][2],
    }


def _move(work, row, state, **data):
    fields = {**data, "state": state}
    if state in TERMINAL:
        fields["closed_at"] = work.now
    query = ", ".join(f"{key}=?" for key in fields)
    work.conn.execute(
        f"UPDATE practice_sessions SET version=version+1, {query} WHERE id=? AND version=?",
        (*fields.values(), row["id"], row["version"]),
    )
    if state in TERMINAL and row["proposal_id"]:
        work.conn.execute(
            """UPDATE governance_proposals SET status='stale', version=version+1
               WHERE id=? AND status='pending'""",
            (row["proposal_id"],),
        )
    if state in TERMINAL and row["question_id"]:
        work.conn.execute(
            """UPDATE chat_mini_questions SET state='canceled',version=version+1,snooze_until=NULL
               WHERE question_id=? AND state IN ('pending','snoozed')""",
            (row["question_id"],),
        )


def withdraw_on_restore(conn: Connection, project: str, identifier: str, now: int) -> None:
    """Close the old permission request, including any associated ballot and mini question."""
    work = Work(conn, project, now)
    for row in _sessions(conn, project, current=True, identifier=identifier):
        _move(work, row, "stale", reason="access_changed", specialist=None, specialist_reply=None)


def _invalidate(work, row):
    owner = row["member_id"]
    if not work.authority or owner not in work.people or work.people[owner][2] != row["epoch"]:
        _move(work, row, "stale", reason="access_changed")
        return
    if reason := _main_work(work, owner, row["task_id"], row["assignment_version"]):
        _move(work, row, "return_to_work", reason=reason[0], return_task_id=reason[1])
        return
    if row["question_id"]:
        question = work.conn.execute(
            "SELECT state FROM chat_mini_questions WHERE question_id=?", (row["question_id"],)
        ).fetchone()
        if not question or question[0] in {"refused", "canceled"}:
            _move(work, row, "stopped", reason="withdrawn")
            return
    if row["authority"] and _authority(work) != json.loads(row["authority"]):
        _move(work, row, "stale", reason="authority_changed")
        return
    if row["state"] in {"specialist", "deferred"}:
        specialist = _candidate(work, owner, row["direction"])
        if not specialist or not row["specialist"] or specialist != json.loads(row["specialist"]):
            _move(
                work, row, "interest", specialist=None, specialist_reply=None, deferred_until=None
            )
        elif row["state"] == "deferred" and row["deferred_until"] <= work.now:
            _move(work, row, "specialist", deferred_until=None)
    if row["state"] == "voting":
        proposal = work.conn.execute(
            "SELECT status FROM governance_proposals WHERE id=?", (row["proposal_id"],)
        ).fetchone()
        if not proposal or proposal[0] not in {"pending", "accepted"}:
            _move(
                work,
                row,
                "declined" if proposal and proposal[0] == "rejected" else "stale",
                reason="collective_decision",
            )


def _notify(work):
    notices = Addressed(work.conn, work.project, "practice", work.now, work.people)
    for row in _sessions(work.conn, work.project, current=True):
        version = [row["id"], row["version"]]
        state = row["state"]
        if state == "specialist":
            notices.send(json.loads(row["specialist"])[0], "work_capacity_request", "info", version)
        if state in {"permission", "voting"}:
            auth = json.loads(row["authority"])
            for recipient in auth.get("voters") or [auth["person"]]:
                notices.send(
                    recipient,
                    "work_capacity_request",
                    "info",
                    version,
                    grant=auth.get("grant"),
                    until=auth.get("until"),
                )
        if state in {"coordination", "offered", "deferred"} or (
            state == "interest" and row["version"] > 1
        ):
            notices.send(row["member_id"], "practice_changed", "info", version)
    if work.authority:
        seen = set()
        for row in _sessions(work.conn, work.project):
            owner = row["member_id"]
            if owner in seen or owner not in work.people or work.people[owner][2] != row["epoch"]:
                continue
            seen.add(owner)
            if row["state"] == "return_to_work":
                notices.send(owner, "practice_return", "info", [row["id"], row["version"]])
    notices.finish()


def refresh(conn, project, now=None):
    if (
        conn.execute("PRAGMA user_version").fetchone()[0] < 38
        or not conn.execute(
            """SELECT 1 FROM practice_sessions WHERE project_id=?
           UNION ALL SELECT 1 FROM addressed_access WHERE project_id=? AND channel='practice'
           LIMIT 1""",
            (project, project),
        ).fetchone()
    ):
        return
    work = Work(conn, project, int(time()) if now is None else now)
    for row in _sessions(conn, project, current=True):
        _invalidate(work, row)
    _notify(work)


def _roles(work, row, member, epoch):
    roles = []
    if row["member_id"] == member and row["epoch"] == epoch:
        roles.append("owner")
    if row["state"] in {"specialist", "deferred"} and row["specialist"]:
        if json.loads(row["specialist"])[:2] == [member, epoch]:
            roles.append("specialist")
    if row["state"] == "permission" and row["authority"]:
        auth = json.loads(row["authority"])
        if (auth.get("person"), auth.get("epoch")) == (member, epoch) and auth == _authority(work):
            roles.append("manager")
    return roles


def _view(work, row, member, epoch):
    roles = _roles(work, row, member, epoch)
    if not roles:
        raise not_found("Обращение")
    state = row["state"]
    owner = row["member_id"]
    actions = []
    result = {"id": row["id"], "version": row["version"], "state": state, "roles": roles}
    if "owner" in roles:
        result.update(
            task_id=row["task_id"],
            direction=row["direction"],
            reason=row["reason"],
            return_task_id=row["return_task_id"],
            specialist_reply=row["specialist_reply"],
            proposal_id=row["proposal_id"],
        )
        if state not in TERMINAL:
            actions.append("stop")
        if state == "interest":
            candidate = _candidate(work, owner, row["direction"])
            if candidate:
                result.update(candidate_id=candidate[0], request=SPECIALIST_ASK)
                actions.append("ask_specialist")
        if state == "coordination" or (state == "interest" and "candidate_id" not in result):
            auth = _authority(work)
            result.update(
                recipient_ids=list(auth.get("voters") or [auth["person"]]), request=PERMISSION_ASK
            )
            actions.append("ask_manager")
        if state in {"offered", "started"}:
            result["exercise"] = {
                "instruction": EXERCISES.get(normalized(row["direction"]), GENERIC),
                "isolation": LIMITS,
                "synthetic_only": True,
            }
            actions.append("start" if state == "offered" else "complete")
    if "specialist" in roles:
        result.update(request=SPECIALIST_ASK, direction=row["direction"])
        actions.extend(["no_work", "work_found", "decline", "defer"])
    if "manager" in roles:
        result.update(
            request=PERMISSION_ASK, participant_id=owner, specialist_reply=row["specialist_reply"]
        )
        actions.extend(["permit", "deny", "work_planned"])
    result.update(allowed_actions=actions, deferred_until=row["deferred_until"])
    result["basis"] = digest(result)
    return result


def view_all(work, member, epoch):
    rows = _sessions(work.conn, work.project)
    return [_view(work, row, member, epoch) for row in rows if _roles(work, row, member, epoch)]


def _vote(work, member, identifier):
    from backend.services import governance

    project = work.project
    actor = work.people[member][0]
    payload = {"participant_id": member, "request": PERMISSION_ASK}
    basis = governance._basis(work.conn, project, "practice_window", payload, work.now)
    deadline = governance._deadline(work.conn, project, None, None, work.now)
    work.conn.execute(
        """INSERT INTO governance_proposals
           (id,project_id,author_id,kind,payload,basis,status,deadline,collective)
           VALUES (?,?,?,'practice_window',?,?,'pending',?,1)""",
        (identifier, project, actor, encode(payload), basis, deadline),
    )
    work.conn.executemany(
        "INSERT INTO governance_ballots VALUES (?,?,NULL)",
        [(identifier, m) for m in governance_policy.participants(work.conn, project)],
    )


def apply_vote(conn, project, proposal, now):
    work = Work(conn, project, now)
    row = next(
        (
            r
            for r in _sessions(conn, project, current=True)
            if r["proposal_id"] == proposal and r["state"] == "voting"
        ),
        None,
    )
    if (
        not row
        or not work.authority
        or json.loads(row["authority"]) != _authority(work)
        or _main_work(work, row["member_id"], row["task_id"], row["assignment_version"])
    ):
        raise DomainError("practice_changed", "Согласование утратило актуальность.")
    _move(work, row, "offered")
    _notify(work)


def _decide(work, row, body, card):
    if body.expected_version != row["version"] or body.expected_basis != card["basis"]:
        raise DomainError("version_conflict", "Изменились условия обращения.")
    action = body.action
    if action not in card["allowed_actions"]:
        raise DomainError("practice_action_denied", "Сейчас это действие недоступно.", 403)
    if (action == "defer") != (body.until is not None) or (action == "work_found") != (
        body.task_id is not None
    ):
        raise DomainError("invalid_practice_action", "Проверьте параметры решения.", 422)
    if action in {"ask_manager", "ask_specialist"} and body.explicit_consent is not True:
        raise DomainError("consent_required", "Нужно согласие на эту просьбу.", 422)
    if action == "ask_specialist":
        candidate = _candidate(work, row["member_id"], row["direction"])
        _move(work, row, "specialist", specialist=encode(candidate))
    elif action == "defer":
        if body.until.timestamp() <= work.now:
            raise DomainError("invalid_snooze", "Выберите будущее время.", 422)
        _move(work, row, "deferred", deferred_until=int(body.until.timestamp()))
    elif action in {"decline", "no_work"}:
        _move(work, row, "coordination", specialist_reply=action, deferred_until=None)
    elif action == "ask_manager":
        auth = _authority(work)
        if auth["mode"] == "collective":
            proposal = str(uuid4())
            _vote(work, row["member_id"], proposal)
            _move(work, row, "voting", authority=encode(auth), proposal_id=proposal)
        else:
            _move(work, row, "permission", authority=encode(auth))
    elif action == "work_found":
        task = work.tasks.get(str(body.task_id))
        if (
            not task
            or task["status"] not in {"todo", "in_progress"}
            or (normalized(task["direction"]) != normalized(row["direction"]))
        ):
            raise DomainError("task_not_available", "Уточните доступную работу.")
        _move(
            work, row, "return_to_work", reason="coordinate_assignment", return_task_id=task["id"]
        )
    elif action == "work_planned":
        _move(work, row, "return_to_work", reason="manager_plan")
    else:
        _move(
            work,
            row,
            {
                "stop": "stopped",
                "permit": "offered",
                "deny": "declined",
                "start": "started",
                "complete": "completed",
            }[action],
        )


def _create(work, member, epoch, body):
    task = work.tasks.get(str(body.task_id))
    if not task or not _assigned(task, member) or work.people[member][1] == "mentor":
        raise not_found("Задача")
    if _main_work(work, member, task["id"], task["assignment_version"]):
        raise DomainError(
            "practice_deferred_for_work", "Сначала проверьте основную работу и её покрытие."
        )
    if any(row["member_id"] == member for row in _sessions(work.conn, work.project, current=True)):
        raise DomainError("practice_active", "Продолжите или остановите текущее упражнение.")
    direction = normalized(body.direction or task["direction"])
    if direction not in EXERCISES and not any(
        normalized(t["direction"]) == direction for t in work.tasks.values()
    ):
        raise DomainError("unknown_practice_direction", "Выберите направление упражнения.", 422)
    check_material(direction)
    question = hako_mini.open_for_task(
        work.conn,
        work.project,
        work.people[member][0],
        body.task_id,
        body.expected_source_version,
        scenario="optional_practice",
        now=datetime.fromtimestamp(work.now, UTC),
    )
    identifier = str(uuid4())
    work.conn.execute(
        """INSERT INTO practice_sessions
           (id,project_id,member_id,epoch,task_id,assignment_version,question_id,direction,state,created_at)
           VALUES (?,?,?,?,?,?,?,?,'interest',?)""",
        (
            identifier,
            work.project,
            member,
            epoch,
            task["id"],
            task["assignment_version"],
            question["question_id"] if question["state"] in hako_mini.OPEN else None,
            direction,
            work.now,
        ),
    )
    return identifier


def command(work, member, epoch, key, body, identifier=None):
    conn = work.conn
    scope = work.project, member, epoch, key
    stamp = digest([identifier, body.model_dump(mode="json")])
    earlier = conn.execute(
        """SELECT session_id,digest FROM practice_actions
           WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
        scope,
    ).fetchone()
    if earlier:
        if earlier[1] != stamp:
            raise DomainError("idempotency_conflict", "Ключ уже использован для другого решения.")
        return {"id": earlier[0]}
    if not identifier:
        identifier = _create(work, member, epoch, body)
        action = "interest"
    else:
        rows = _sessions(conn, work.project, identifier=identifier)
        if not rows:
            raise not_found("Обращение")
        _decide(work, rows[0], body, _view(work, rows[0], member, epoch))
        action = body.action
    conn.execute(
        "INSERT INTO practice_actions VALUES (?,?,?,?,?,?,?,?)",
        (*scope, identifier, action, stamp, work.now),
    )
    _notify(work)
    return {"id": identifier}
