"""Addressed assistance on an actual working blocker. Private chat never becomes a handoff."""

import hashlib
import json
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from time import time
from unicodedata import normalize
from uuid import UUID, uuid4

from backend.ai.hako_context import check_material
from backend.database.defense import project_completed
from backend.database.launch import stages
from backend.database.membership import live_project
from backend.database.planning import basis, plan_version
from backend.database.store import encode
from backend.services import governance_policy as policy
from backend.services import hako_mini, hako_tool_profile, sync_publish
from backend.services.addressed import Addressed
from backend.services.errors import DomainError, not_found
from backend.services.governance_policy import mentor_grant
from backend.services.planning import _review_tasks, confirmed_directions

OPEN = {"requested", "deferred", "accepted"}
OUTCOMES = {"declined", "expired", "stale", "answered"}
GUIDE = {
    "contradiction": "Сопоставьте ожидаемое поведение и наблюдаемый результат по одному критерию.",
    "repeated_failure": "Исключите уже проверенные гипотезы и воспроизведите минимальный пример.",
    "missing_information": "Запросите у ответственного недостающий контракт или пример входа.",
    "specialist_needed": "Уточните один рабочий вопрос и запросите помощь по нему.",
    "dependency_change": "Сверьте актуальную предпосылку и повторите зависимую проверку.",
    "requirement_risk": "Проверьте обязательный критерий по исходному требованию и доказательству.",
    "deadline_risk": "Сверьте оставшееся окно и резерв проверки обязательного результата.",
    "integration_risk": "Проверьте согласованный контракт и воспроизведите сценарий стыка.",
    "tool_exhausted": "Сохраните результат. Продолжите вручную или подготовьте пакет продолжения.",
    "service_unavailable": "Сохраните результат и проверьте согласованную альтернативу.",
    "person_unavailable": "Уточните возможность перераспределения работы с явным согласием.",
    "security_risk": "Ограничьте доступ к чувствительным данным и сообщите о риске ответственным.",
    "blocker": "Уточните воспроизводимое препятствие и проверьте ближайший доступный шаг.",
}


def digest(value) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _rows(conn, project, *, blocker=None):
    cur = conn.cursor()
    cur.row_factory = Row
    return cur.execute(
        """SELECT s.*,b.task_id,b.related_task_id,b.kind,b.resolved_at,
                  q.state AS mini_state,q.snooze_until
           FROM work_support s JOIN task_blockers b ON b.id=s.blocker_id
           LEFT JOIN chat_mini_questions q ON q.question_id=s.question_id
           WHERE s.project_id=? AND s.closed_at IS NULL AND (? IS NULL OR s.blocker_id=?)
           ORDER BY s.rowid DESC""",
        (project, blocker, blocker),
    ).fetchall()


def normalized(value: str) -> str:
    return normalize("NFKC", value).strip().casefold()


class Work:
    """One transactional view of tasks, approved responsibility, membership and authority."""

    def __init__(self, conn: Connection, project: str, now: int):
        self.conn, self.project, self.now = conn, project, now
        self.people = sync_publish.roster(conn, project)
        self.plan = plan_version(conn, project, state="approved")
        self.tasks = {}
        self.roles = {}
        self.confirmed = {}
        self.authority = None
        if not self.plan or project_completed(conn, project) or not live_project(conn, project):
            return
        self.authority = policy.read(conn, project, now)
        tasks, _ = _review_tasks(conn, project, self.plan, basis(conn, project))
        self.tasks = {task["id"]: task for task in tasks}
        approved = stages(conn, project)[3]
        if approved:
            self.roles = {
                item["membership_id"]: {
                    normalized(role) for role in [item["primary"], *item["additional"]]
                }
                for item in approved["data"]["assignments"]
            }
        for member in {
            t["current_result"]["author_membership_id"] for t in tasks if t["current_result"]
        } & self.people.keys():
            self.confirmed[member] = {
                normalized(row["direction"]) for row in confirmed_directions(conn, tasks, member)
            }

    def live(self, row) -> bool:
        task = self.tasks.get(row["task_id"])
        return bool(
            task
            and not row["resolved_at"]
            and task["execution"]["work_status"] in {"todo", "in_progress"}
            and task["assignee_membership_id"] == row["member_id"]
            and task["assignment_version"] == row["assignment_version"]
            and row["member_id"] in self.people
            and self.people[row["member_id"]][2] == row["epoch"]
        )

    def linked(self, task, related=None) -> set[str]:
        ids = set(task["depends_on"]) | {
            t["id"] for t in self.tasks.values() if task["id"] in t["depends_on"]
        }
        if related:
            ids.add(related)
        return ids & self.tasks.keys()

    def candidates(self, member: str, direction: str, *, task=None, related=None, practice=False):
        """Ordered by relevant work relationship only. Never return private profiles or guesses."""
        domain = normalized(direction)
        direct = set()
        neighboring = set()
        if task:
            direct.update(task["additional_assignee_membership_ids"])
            for tid in self.linked(task, related):
                other = self.tasks[tid]
                if other["status"] == "canceled":
                    continue
                neighboring.update(
                    [other["assignee_membership_id"], *other["additional_assignee_membership_ids"]]
                )
        choices = {}
        for candidate, (_, role, epoch, *_) in sorted(self.people.items()):
            if candidate == member:
                continue
            grant = None
            if role == "mentor":
                if practice:
                    continue
                if task and candidate == task["reviewer_membership_id"]:
                    relation = "task"
                elif grant := mentor_grant(self.conn, self.project, candidate, epoch, self.now):
                    relation = "team"
                else:
                    continue
            elif role not in {"member", "teamlead"}:
                continue
            elif not practice and candidate in direct:
                relation = "collaborator"
            elif not practice and candidate in neighboring:
                relation = "dependency"
            elif domain in self.confirmed.get(candidate, set()):
                relation = "confirmed"
            elif domain in self.roles.get(candidate, set()):
                relation = "role"
            elif any(
                normalized(t["direction"]) == domain
                and t["status"] not in {"done", "canceled"}
                and candidate == t["assignee_membership_id"]
                for t in self.tasks.values()
            ):
                relation = "responsibility"
            else:
                continue
            choices[candidate] = [candidate, epoch, relation, grant]
        order = (
            "collaborator",
            "dependency",
            "confirmed",
            "responsibility",
            "role",
            "task",
            "team",
        )
        return sorted(choices.values(), key=lambda value: order.index(value[2]))

    def managers(self, task, related=None, *, include_mentors=True):
        """Select the actual decision-maker, or affected developers in collective mode."""
        targets = {}
        state = self.authority
        if state.mode in {"solo", "teamlead"}:
            targets[state.leader] = [state.leader, self.people[state.leader][2], "lead", None]
        elif state.coordinator and state.actions & {"responsibility", "replan"}:
            grant = self.conn.execute(
                """SELECT id FROM governance_delegations WHERE project_id=? AND recipient_id=?
                   AND scope='coordinator' AND accepted_at IS NOT NULL AND revoked_at IS NULL
                   AND membership_epoch=? AND expires_at>? ORDER BY rowid DESC LIMIT 1""",
                (self.project, state.coordinator, self.people[state.coordinator][2], self.now),
            ).fetchone()
            if grant:
                targets[state.coordinator] = [
                    state.coordinator,
                    self.people[state.coordinator][2],
                    "coordinator",
                    grant[0],
                ]
        if not targets:
            for tid in sorted(self.linked(task, related) | {task["id"]}):
                item = self.tasks[tid]
                for member in [
                    item["assignee_membership_id"],
                    *item["additional_assignee_membership_ids"],
                ]:
                    if member in self.people:
                        targets[member] = [member, self.people[member][2], "affected", None]
        if include_mentors:
            for member, (_, role, epoch, *_) in self.people.items():
                if role != "mentor" or member in targets:
                    continue
                if member == task["reviewer_membership_id"]:
                    targets[member] = [member, epoch, "task", None]
                elif grant := mentor_grant(self.conn, self.project, member, epoch, self.now):
                    targets[member] = [member, epoch, "team", grant]
        return targets

    def contacts(self, row):
        task = self.tasks[row["task_id"]]
        return self.candidates(
            row["member_id"], task["direction"], task=task, related=row["related_task_id"]
        )

    def status(self, row):
        status = row["contact_state"]
        if not status or status in {"withdrawn", "stale", "expired"}:
            return status
        if json.loads(row["contact"]) not in self.contacts(row):
            return "stale"
        if row["contact_until"] <= self.now:
            return "expired"
        return status

    def urgent(self, row):
        task = self.tasks[row["task_id"]]
        if task["priority"] == "critical" or row["circumstance"] == "security_risk":
            return True
        if any(
            self.tasks[tid]["priority"] == "critical"
            and self.tasks[tid]["status"] not in {"done", "canceled"}
            for tid in task["execution"]["downstream_task_ids"]
        ):
            return True
        return _near(task, self.now) and (task["required"] or task["integration"])

    def audience(self, row):
        task = self.tasks[row["task_id"]]
        if self.urgent(row) or row["escalation"] == "blocked":
            targets = self.managers(task, row["related_task_id"])
            if self.urgent(row):
                for tid in self.linked(task, row["related_task_id"]) | {task["id"]}:
                    link = self.tasks[tid]
                    if link["status"] in {"done", "canceled"}:
                        continue
                    for person in [
                        link["assignee_membership_id"],
                        *link["additional_assignee_membership_ids"],
                    ]:
                        if person in self.people:
                            targets.setdefault(
                                person, [person, self.people[person][2], "affected", None]
                            )
            return targets
        if row["escalation"] == "consented":
            allowed = self.managers(task, row["related_task_id"], include_mentors=False)
            return {k: v for k, v in allowed.items() if v in json.loads(row["audience"])}
        return {}


def discussion_specialist(conn: Connection, project: str, blocker: str, now: int) -> str | None:
    """A current, agreed contact can receive a separate voluntary invitation."""
    for row in _rows(conn, project, blocker=blocker):
        if row["circumstance"] != "specialist_needed" or row["contact_state"] not in {
            "accepted",
            "answered",
        }:
            continue
        work = Work(conn, project, now)
        if work.live(row) and work.status(row) in {"accepted", "answered"}:
            member = json.loads(row["contact"])[0]
            if work.people[member][1] in {"member", "teamlead"}:
                return member
    return None


def _invite(work, member, blocker):
    from backend.services import discussions

    before = work.conn.row_factory
    try:
        discussions.propose_critical_blocker(
            work.conn, work.project, work.people[member][0], blocker, work.now
        )
    finally:
        work.conn.row_factory = before


def _near(task, now):
    value = task.get("deadline") or task.get("planned_end")
    return bool(value and 0 < datetime.fromisoformat(value).timestamp() - now <= 900)


def _personal_steps(work, row):
    task = work.tasks[row["task_id"]]
    result = [GUIDE[row["circumstance"]]]
    if row["circumstance"] in {"tool_exhausted", "service_unavailable"}:
        tools = hako_tool_profile.declarations(work.conn, row["member_id"], row["epoch"])
        result.extend(
            "Доступен по вашему заявлению бесплатный инструмент " + tool["id"]
            for tool in tools
            if tool["access"] == "free" and tool["availability"] == "available"
        )
        result.append(
            "Перенесите пакет продолжения вручную. Не сообщайте ключи или закрытые данные."
        )
    if task["depends_on"]:
        result.append("Сверьте входы зависимостей с действующей версией результата.")
    if row["failed_at"]:
        result.append(
            "Измените проверку, подключите специалиста или сообщите минимальный рабочий факт."
        )
    return result


def _card(work, row, member):
    task = work.tasks[row["task_id"]]
    status = work.status(row)
    owner = member == row["member_id"]
    audience = work.audience(row)
    target = json.loads(row["contact"]) if row["contact"] else None
    specialist = bool(target and target[0] == member and status in OPEN | {"answered", "declined"})
    if not owner and not specialist and member not in audience:
        return None
    urgent = work.urgent(row)
    affected = sorted(set(task["execution"]["downstream_task_ids"]) | {task["id"]})
    if work.people[member][1] == "mentor" and (
        audience.get(member, [None, None, None])[2] == "task"
        or (specialist and target[2] == "task")
    ):
        affected = [task["id"]]
    fact = {
        "task_id": task["id"],
        "circumstance": row["circumstance"],
        "consequence": "dependency_blocked" if len(affected) > 1 else "work_blocked",
        "affected_task_ids": affected,
        "action": GUIDE[row["circumstance"]],
        "responsible_id": row["member_id"],
    }
    # Keep the contact preview identical to the minimal recipient view.
    if owner:
        choices = work.contacts(row)
        manager = work.managers(task, row["related_task_id"], include_mentors=False)
        manager.pop(member, None)
        current = choices[0] if choices else None
        actions = []
        if not row["dismissed"]:
            if current and not status:
                actions.append("request_specialist")
            if status in OPEN | {"answered"}:
                actions.append("withdraw")
            if not row["failed_at"]:
                actions.append("report_unresolved")
            if (
                (row["failed_at"] or status in OUTCOMES)
                and not row["escalation"]
                and manager
                and not urgent
            ):
                actions.append("consent_escalation")
            if row["failed_at"] and row["escalation"] != "blocked" and not urgent:
                actions.append("confirm_blocked")
            if row["escalation"] == "consented":
                actions.append("revoke_escalation")
            actions.extend(["still_working", "dismiss"])
        else:
            actions.append("resume")
        if "withdraw" not in actions and status in OPEN | {"answered"}:
            actions.append("withdraw")
        if row["escalation"] == "consented" and "revoke_escalation" not in actions:
            actions.append("revoke_escalation")
        preview = (
            target if status in OPEN | {"answered", "declined"} else current if not status else None
        )
        recipients = sorted(manager)
        nominated = any(
            v[2] in {"team", "task", "coordinator"} for v in work.managers(task).values()
        )
        private = {
            "question_id": row["question_id"],
            "suggested_steps": _personal_steps(work, row),
            "candidate_id": preview[0] if preview else None,
            "escalation_recipient_ids": recipients,
            "mentor_available": nominated,
            "fallback": None
            if nominated
            else "Обратитесь к организаторам через владельца или тимлида.",
            "specialist_preview": _minimum(task, row),
        }
        binding = [
            current,
            sorted(manager.values()),
            sorted(work.managers(task, row["related_task_id"]).values()),
            work.authority.version,
            task["version"],
            status,
        ]
    elif specialist:
        private = None
        actions = (
            ["accept", "decline", "defer"]
            if status in {"requested", "deferred"}
            else ["answer", "decline"]
            if status == "accepted"
            else []
        )
        binding = [target, task["version"], status]
    else:
        private = None
        actions = []
        binding = [audience[member], task["version"]]
    if not owner and member not in audience:
        fact = _minimum(task, row)
    is_contact = owner or specialist
    return {
        "id": row["id"],
        "fact": fact,
        "role": "assignee" if owner else "specialist" if specialist else "responsible",
        "severity": "critical"
        if urgent
        else "high"
        if row["escalation"] == "blocked"
        else "warning",
        "version": row["version"] if is_contact else task["version"],
        "basis": digest([row["id"], member, binding]),
        "private": private,
        "contact_state": status if is_contact else None,
        "until": row["contact_until"] if is_contact and status in OPEN else None,
        "deferred_until": row["deferred_until"] if is_contact and status == "deferred" else None,
        "advice": row["advice"] if is_contact and status == "answered" else None,
        "escalated": member in audience or (owner and bool(audience)),
        "allowed_actions": actions,
    }


def _minimum(task, row):
    return {
        "task_id": task["id"],
        "circumstance": row["circumstance"],
        "consequence": "work_blocked",
        "affected_task_ids": [task["id"]],
        "action": GUIDE[row["circumstance"]],
        "responsible_id": row["member_id"],
    }


def listing(conn: Connection, project: str, actor: str, now: int) -> list:
    member, _, _ = policy.identity(conn, project, actor)
    work = Work(conn, project, now)
    return [
        card
        for row in _rows(conn, project)
        if work.live(row) and (card := _card(work, row, member))
    ]


def _start(work, task, blocker, circumstance, now):
    member = task["assignee_membership_id"]
    if member not in work.people or work.people[member][1] == "mentor":
        return
    conn, project = work.conn, work.project
    actor, _, epoch, *_ = work.people[member]
    question = None
    previous = conn.execute(
        """SELECT question_id FROM chat_mini_questions q WHERE member_id=? AND membership_epoch=?
           AND source_blocker_id=? AND NOT EXISTS (
               SELECT 1 FROM work_support WHERE question_id=q.question_id)
           ORDER BY rowid DESC LIMIT 1""",
        (member, epoch, blocker["id"]),
    ).fetchone()
    if previous:
        question = previous[0]
    elif (
        task["priority"] in {"critical", "high"} or circumstance != "blocker" or task["integration"]
    ):
        before = conn.row_factory
        try:
            scenario = "critical_blocker" if task["priority"] == "critical" else "work_blocker"
            # Several open blockers can be assigned together. Each needs its own question.
            version = task["version"]
            while conn.execute(
                """SELECT 1 FROM chat_mini_questions WHERE member_id=? AND membership_epoch=?
                   AND task_id=? AND source_version=? AND scenario=?""",
                (member, epoch, task["id"], version, scenario),
            ).fetchone():
                version += 1
            opened = hako_mini.open_for_task(
                conn,
                project,
                actor,
                UUID(task["id"]),
                work.plan["version"],
                scenario=scenario,
                now=datetime.fromtimestamp(now, UTC),
                blocker_id=blocker["id"],
                task_version=version,
            )
            question = opened["question_id"]
        finally:
            conn.row_factory = before
    conn.execute(
        """INSERT INTO work_support
           (id,project_id,blocker_id,member_id,epoch,assignment_version,started_at,circumstance,question_id)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            str(uuid4()),
            project,
            blocker["id"],
            member,
            epoch,
            task["assignment_version"],
            now,
            circumstance,
            question,
        ),
    )
    if circumstance != "blocker" or task["priority"] in {"critical", "high"} or task["integration"]:
        _invite(work, member, blocker["id"])


def _send(work, row, notices):
    task = work.tasks[row["task_id"]]
    state = work.status(row)
    if state != row["contact_state"]:
        work.conn.execute(
            """UPDATE work_support SET contact_state=?,advice=NULL,version=version+1
               WHERE id=?""",
            (state, row["id"]),
        )
    if state in OPEN and (state != "deferred" or row["deferred_until"] <= work.now):
        member, _, _, grant = json.loads(row["contact"])
        notices.send(
            member,
            "work_help_request",
            "info",
            [row["id"], state, row["deferred_until"]],
            task=task["id"],
            grant=grant,
            until=row["contact_until"],
        )
    if state and state not in {"withdrawn", "requested"} and not row["dismissed"]:
        notices.send(
            row["member_id"],
            "work_help_changed",
            "info",
            [row["id"], state, row["deferred_until"]],
            task=task["id"],
        )
    urgent = work.urgent(row)
    escalation_decision = (
        None
        if urgent
        else work.conn.execute(
            """SELECT max(rowid) FROM support_actions WHERE support_id=?
           AND action IN ('consent_escalation','confirm_blocked')""",
            (row["id"],),
        ).fetchone()[0]
    )
    audience = work.audience(row)
    if (
        audience
        and not work.conn.execute(
            """SELECT 1 FROM governance_proposals WHERE project_id=? AND kind='replan'
           AND json_extract(payload,'$.source_blocker_id')=? AND status IN
               ('accepted','rejected','pending')""",
            (work.project, row["blocker_id"]),
        ).fetchone()
    ):
        for member, _, _, grant in work.managers(
            task, row["related_task_id"], include_mentors=False
        ).values():
            if member in audience:
                notices.send(
                    member,
                    "work_replan",
                    "high",
                    [row["id"], escalation_decision],
                    task=task["id"],
                    grant=grant,
                )
    for member, _, scope, grant in audience.values():
        affected = (
            [task["id"]]
            if scope == "task"
            else sorted({task["id"], *task["execution"]["downstream_task_ids"]})
        )
        notices.send(
            member,
            "work_critical" if urgent else "work_escalation",
            "critical" if urgent else "high",
            [row["id"], work.authority.version, _near(task, work.now), escalation_decision],
            task=task["id"],
            affected=affected,
            grant=grant,
        )


def refresh(conn: Connection, project: str, now: int | None = None, *, circumstances=None) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 37:
        return
    if not conn.execute(
        """SELECT 1 FROM task_blockers WHERE project_id=? AND resolved_at IS NULL
           UNION ALL SELECT 1 FROM work_support WHERE project_id=? AND closed_at IS NULL
           UNION ALL SELECT 1 FROM addressed_access WHERE project_id=? AND channel='assistance'
           LIMIT 1""",
        (project, project, project),
    ).fetchone():
        return
    now = int(time()) if now is None else now
    work = Work(conn, project, now)
    notices = Addressed(conn, project, "assistance", now, work.people)
    opened = set()
    for row in _rows(conn, project):
        if work.live(row):
            opened.add(row["blocker_id"])
        else:
            conn.execute(
                """UPDATE work_support SET closed_at=?,version=version+1,advice=NULL,
                       contact_state=CASE WHEN contact_state IN ('requested','accepted','deferred')
                                          THEN 'stale' ELSE contact_state END
                   WHERE id=?""",
                (now, row["id"]),
            )
    for task in work.tasks.values():
        if task["execution"]["work_status"] not in {"todo", "in_progress"}:
            continue
        for blocker in task["execution"]["blockers"]:
            if blocker["source"] != "manual" or blocker["id"] in opened:
                continue
            prior = conn.execute(
                "SELECT circumstance FROM work_support WHERE blocker_id=? "
                "ORDER BY rowid DESC LIMIT 1",
                (blocker["id"],),
            ).fetchone()
            reason = (circumstances or {}).get(blocker["id"]) or (prior[0] if prior else "blocker")
            _start(work, task, blocker, reason, now)
    for row in _rows(conn, project):
        if work.live(row):
            _send(work, row, notices)
    notices.finish()
    # Suppress stale reminders immediately, including a refusal or a change of assignee.
    if conn.execute(
        """SELECT 1 FROM notifications WHERE project_id=? AND kind='critical_blocker_reminder'""",
        (project,),
    ).fetchone():
        from backend.services.hako_proactive import _refresh_blocker_notices

        _refresh_blocker_notices(conn, project, now, work.people, not work.tasks)


def _future(value, now, limit=None):
    if (
        not value
        or value.utcoffset() is None
        or value.timestamp() <= now
        or (limit and value.timestamp() >= limit)
    ):
        raise DomainError("invalid_contact_window", "Проверьте срок действия обращения.", 422)
    return int(value.timestamp())


def _changes(work, row, body):
    action, now = body.action, work.now
    if (action == "answer") != (body.advice is not None) or (
        action in {"request_specialist", "defer", "still_working"}
    ) != (body.until is not None):
        raise DomainError("invalid_support_action", "Проверьте поля действия.", 422)
    if action == "request_specialist":
        return {
            "contact": encode(work.contacts(row)[0]),
            "contact_state": "requested",
            "contact_until": _future(body.until, now),
        }
    if action == "defer":
        return {
            "contact_state": "deferred",
            "deferred_until": _future(body.until, now, row["contact_until"]),
        }
    if action == "answer":
        check_material(body.advice)
        return {"contact_state": "answered", "advice": body.advice}
    if action in {"decline", "accept", "withdraw"}:
        return {
            "contact_state": {"decline": "declined", "accept": "accepted", "withdraw": "withdrawn"}[
                action
            ],
            "deferred_until": None,
            "advice": None,
        }
    if action == "report_unresolved":
        return {"failed_at": now}
    if action == "consent_escalation":
        recipients = work.managers(
            work.tasks[row["task_id"]], row["related_task_id"], include_mentors=False
        )
        recipients.pop(row["member_id"], None)
        return {"escalation": "consented", "audience": encode(sorted(recipients.values()))}
    if action == "revoke_escalation":
        return {"escalation": None, "audience": None}
    if action == "confirm_blocked":
        return {"escalation": "blocked", "audience": None}
    if action in {"dismiss", "resume", "still_working"}:
        if row["question_id"] and row["mini_state"] in hako_mini.OPEN:
            until = None
            mini_state = "pending"
            if action == "dismiss":
                mini_state = "refused"
            elif action == "still_working":
                _future(body.until, now)
                until = body.until.astimezone(UTC).isoformat()
                mini_state = "snoozed"
            work.conn.execute(
                """UPDATE chat_mini_questions SET state=?,snooze_until=?,version=version+1
                   WHERE question_id=?""",
                (mini_state, until, row["question_id"]),
            )
        return {"dismissed": int(action == "dismiss")}
    raise DomainError("invalid_support_action", "Проверьте действие.", 422)


def act(
    conn: Connection, project: str, actor: str, identifier: str, key: str, body, now: int
) -> dict:
    member, _, epoch = policy.identity(conn, project, actor)
    work = Work(conn, project, now)
    row = next((r for r in _rows(conn, project) if r["id"] == identifier and work.live(r)), None)
    view = _card(work, row, member) if row else None
    if not view:
        raise not_found("Обращение")
    signature = digest([identifier, body.model_dump(mode="json")])
    scope = (project, member, epoch, key)
    previous = conn.execute(
        "SELECT digest FROM support_actions WHERE project_id=? "
        "AND member_id=? AND epoch=? AND request_key=?",
        scope,
    ).fetchone()
    if previous:
        if previous[0] != signature:
            raise DomainError("idempotency_conflict", "Ключ уже использован для другого решения.")
        return view
    if view["basis"] != body.expected_basis or view["version"] != body.expected_version:
        raise DomainError("version_conflict", "Условия обращения изменились.")
    if body.action not in view["allowed_actions"]:
        raise DomainError("support_action_unavailable", "Действие недоступно.", 403)
    changes = _changes(work, row, body)
    # Only internal column names from the closed action set above.
    fields = ",".join(f"{name}=?" for name in changes)
    conn.execute(
        f"UPDATE work_support SET {fields},version=version+1 WHERE id=?",
        (*changes.values(), identifier),
    )
    conn.execute(
        "INSERT INTO support_actions VALUES (?,?,?,?,?,?,?,?)",
        (*scope, identifier, body.action, signature, now),
    )
    refresh(conn, project, now)
    row = next(r for r in _rows(conn, project) if r["id"] == identifier)
    if body.action == "accept" and row["circumstance"] == "specialist_needed":
        _invite(work, row["member_id"], row["blocker_id"])
    return _card(work, row, member)


def diagnostic_retry(
    conn: Connection, project: str, actor: str, task_id: str, now: datetime
) -> None:
    """Only private, distinct unsuccessful checks are counted. They never trigger escalation."""
    member, _, epoch = policy.identity(conn, project, actor)
    row = next(
        (
            r
            for r in _rows(conn, project)
            if r["member_id"] == member and r["epoch"] == epoch and r["task_id"] == task_id
        ),
        None,
    )
    if (
        not row
        or row["dismissed"]
        or row["mini_state"] in {"refused", "canceled", "snoozed", "pending"}
    ):
        return
    work = Work(conn, project, int(now.timestamp()))
    if not work.live(row):
        return
    attempts = conn.execute(
        """SELECT attempted_check,outcome FROM hako_diagnostic_attempts
           WHERE project_id=? AND member_id=? AND membership_epoch=? AND task_id=?
             AND unixepoch(created_at)>=? ORDER BY rowid DESC LIMIT 6""",
        (project, member, epoch, task_id, row["started_at"]),
    )
    failed = set()
    for check, outcome in attempts:
        if outcome == "reported_resolved":
            break
        if outcome in {"reproduced", "inconclusive"}:
            failed.add(normalized(check))
    if len(failed) < 2:
        return
    if conn.execute(
        """SELECT 1 FROM chat_mini_questions WHERE source_blocker_id=? AND member_id=?
           AND membership_epoch=? AND scenario='diagnostic_retry'""",
        (row["blocker_id"], member, epoch),
    ).fetchone():
        return
    prior = conn.row_factory
    try:
        version = conn.execute(
            """SELECT coalesce(max(source_version),0)+1 FROM chat_mini_questions WHERE
               member_id=? AND membership_epoch=? AND task_id=? AND scenario='diagnostic_retry'""",
            (member, epoch, task_id),
        ).fetchone()[0]
        question = hako_mini.open_for_task(
            conn,
            project,
            actor,
            UUID(task_id),
            work.plan["version"],
            scenario="diagnostic_retry",
            now=now,
            blocker_id=row["blocker_id"],
            task_version=version,
        )
    finally:
        conn.row_factory = prior
    conn.execute(
        "UPDATE work_support SET question_id=?,version=version+1 WHERE id=?",
        (question["question_id"], row["id"]),
    )
