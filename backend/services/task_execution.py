"""Working status, blocking causes and command checks for the approved task graph."""

from collections import defaultdict, deque
from graphlib import TopologicalSorter
from sqlite3 import Connection
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.api.execution_models import Action, BlockerWrite, ProblemObservation
from backend.database.execution import identity_table
from backend.database.membership import record_event
from backend.database.store import Repository
from backend.services.critical_review import signed_is_current
from backend.services.errors import DomainError, not_found
from backend.services.task_results import (
    RESULT_ACTIONS,
    RESULT_ERRORS,
    allowed,
    completion_context_denial,
    context_fingerprint,
    criteria,
    current_positive,
    draft_is_supported,
    effective_reviews,
    latest_revisions,
    result_denial,
    review_rows,
    summary,
)
from backend.services.technical_state import task_technical_basis

WORKING = frozenset({"todo", "in_progress"})
TRANSITIONS = {
    "start": frozenset({"todo"}),
    "defer": WORKING,
    "cancel": WORKING | {"deferred"},
    "restore": frozenset({"deferred", "canceled"}),
}
LEAD_ACTIONS = frozenset({"defer", "cancel", "restore"})
REVIEW_ACTIONS = RESULT_ACTIONS
MESSAGES = {
    **RESULT_ERRORS,
    "forbidden": "Для действия нужны полномочия тимлида или назначенного исполнителя.",
    "invalid_transition": "Действие недоступно в текущем рабочем статусе.",
    "task_needs_assignment": "Для начала работы нужен действующий основной исполнитель.",
    "plan_task_needs_review": "Проверьте влияние изменений на задачу.",
    "unmet_dependencies": "Сначала завершите обязательные предпосылки.",
    "task_blocked": "Сначала устраните действующие препятствия.",
    "task_reason_required": "Укажите причину решения.",
}


def manual_blockers(
    conn: Connection, project: str, *, task_id: str | None = None, active_only: bool = True
) -> list[dict]:
    cursor = conn.execute(
        """SELECT id,task_id,kind,description,related_task_id,author_id,created_at,
                  resolved_by,resolved_at,resolution
           FROM task_blockers WHERE project_id=? AND (? IS NULL OR task_id=?)
           AND (?=0 OR resolved_at IS NULL) ORDER BY rowid""",
        (project, task_id, task_id, active_only),
    )
    keys = [field[0] for field in cursor.description]
    results = []
    for row in cursor:
        blocker = dict(zip(keys, row, strict=True))
        results.append(
            blocker
            | {
                "source": "manual",
                "state": "resolved" if blocker["resolved_at"] else "active",
            }
        )
    return results


def _server_blocker(task_id: str, kind: str, description: str, **fields: str) -> dict:
    suffix = fields.get("related_task_id", "")
    return {
        "id": str(uuid5(NAMESPACE_URL, f"hakai/task/{task_id}/blocker/{kind}/{suffix}")),
        "task_id": task_id,
        "kind": kind,
        "source": "server",
        "description": description,
        "author_id": None,
        "created_at": None,
        "state": "active",
    } | fields


def dependency_descendants(tasks: list[dict]) -> dict[str, list[str]]:
    """Return transitively affected working UUIDs, including verified tasks for future reviews."""
    dependents = defaultdict(list)
    for task in tasks:
        for parent in task["depends_on"]:
            dependents[parent].append(task["id"])
    results = {}
    for task in tasks:
        seen = set()
        queue = deque(dependents[task["id"]])
        while queue:
            next_id = queue.popleft()
            if next_id not in seen:
                seen.add(next_id)
                queue.extend(dependents[next_id])
        results[task["id"]] = sorted(seen)
    return results


def effective_status(work_status: str, blockers: list[dict]) -> str:
    return "blocked" if work_status in WORKING and blockers else work_status


def project_execution(
    conn: Connection,
    project: str,
    tasks: list[dict],
    requirements: dict,
    basis_ids: dict,
) -> None:
    manual = defaultdict(list)
    for blocker in manual_blockers(conn, project):
        manual[blocker["task_id"]].append(blocker)

    revisions = latest_revisions(conn, project)
    technical_contracts, bindings = task_technical_basis(conn, project)
    live_contracts = {
        row[0]
        for row in conn.execute(
            "SELECT id FROM technical_revisions WHERE project_id=? "
            "AND kind='contract' AND state='approved'",
            (project,),
        )
    }
    people = conn.execute(
        """SELECT count(*) FROM project_memberships
           WHERE project_id=? AND state='active' AND role IN ('teamlead','member')""",
        (project,),
    ).fetchone()[0]
    contributors = defaultdict(set)
    for result, member in conn.execute(
        """SELECT e.revision_id,m.id FROM task_result_evidence e
           JOIN task_result_revisions r ON r.id=e.revision_id
           JOIN project_memberships m ON m.project_id=e.project_id AND m.user_id=e.author_id
           WHERE e.project_id=? AND (r.submitted_at IS NULL OR e.created_at<r.submitted_at)""",
        (project,),
    ):
        contributors[result].add(member)
    by_id = {task["id"]: task for task in tasks}
    descendants = dependency_descendants(tasks)
    graph = TopologicalSorter({task["id"]: task["depends_on"] for task in tasks})
    for id_ in graph.static_order():
        task = by_id[id_]
        status = task["status"]
        unmet = set()
        for parent_id in task["depends_on"]:
            parent = by_id[parent_id]
            joint_ready = (
                task["confirmation_policy"] == "milestone"
                and task["milestone_id"]
                and task["milestone_id"] == parent["milestone_id"]
                and parent.get("joint_milestone_ready")
            )
            if not joint_ready and not (parent.get("result") or {}).get("confirmation_current"):
                unmet.add(parent_id)
                if parent["status"] == "done":
                    unmet.update(parent["unmet_dependency_ids"])
        task["unmet_dependency_ids"] = sorted(unmet)
        blockers = manual[id_] + [
            _server_blocker(
                id_,
                "dependency",
                "Предпосылка ожидает подтверждённого завершения.",
                related_task_id=parent,
                prerequisite_status=by_id[parent]["status"],
            )
            for parent in sorted(unmet)
        ]
        if not technical_contracts.get(id_, set()) <= live_contracts:
            blockers.append(
                _server_blocker(
                    id_,
                    "technical_context",
                    "Пересмотрите редакцию технической зависимости рабочего плана.",
                )
            )
        elif (result := revisions.get(id_)) and not result["closed_at"]:
            bound, current = bindings.get(result["id"], ({}, True))
            required = technical_contracts.get(id_, set())
            if not current or not required <= set(bound.get("contract_revisions", [])):
                blockers.append(
                    _server_blocker(
                        id_,
                        "technical_context",
                        "Свяжите результат с действующим техническим контекстом.",
                    )
                )
        if task["needs_assignment"]:
            blockers.append(_server_blocker(id_, "assignment", MESSAGES["task_needs_assignment"]))
        if task["impact"]["status"] != "unaffected":
            blockers.append(_server_blocker(id_, "plan_review", MESSAGES["plan_task_needs_review"]))
        restore = {
            "deferred": task.pop("deferred_from", None),
            "canceled": task.pop("canceled_from", None),
        }
        reason = (
            next(
                (
                    entry.get("reason")
                    for entry in reversed(task["history"])
                    if entry["kind"] == status
                ),
                None,
            )
            if status in restore
            else None
        )
        if status == "review":
            reason = "Редакция результата передана на человеческую проверку."
        task["criteria"] = criteria(task)
        task["current_result"] = revisions.get(id_)
        task["team_size_for_review"] = people
        task["result_contributors"] = contributors[(task["current_result"] or {}).get("id")]
        task["result_basis"] = basis_ids | {"plan_id": task["plan_id"]}
        task["result_parent_versions"] = [
            (parent_id, (by_id[parent_id].get("result") or {}).get("id"))
            for parent_id in task["depends_on"]
        ]
        local_requirements = [requirements.get(ref) for ref in sorted(task["requirement_ids"])]
        task["result_requirement_basis"] = [
            {key: item[key] for key in ("id", "description", "mandatory", "category")}
            for item in local_requirements
            if item
        ]
        task["result_context"] = context_fingerprint(
            task, task["result_parent_versions"], local_requirements
        )
        task["status"] = effective_status(status, blockers)
        task["execution"] = {
            "work_status": status,
            "previous_work_status": status if task["status"] == "blocked" else None,
            "restore_to_work_status": restore.get(status),
            "status_reason": reason,
            "blockers": blockers,
            "downstream_task_ids": descendants[id_],
            "dependency_review_required": status in {"review", "done"} and bool(unmet),
        }
        if revision := revisions.get(id_):
            if status == "in_progress" and not revision["closed_at"]:
                revision["supported"] = draft_is_supported(conn, task, revision)
            checked = {}
            if status == "review" and not revision["closed_at"]:
                checked = effective_reviews(review_rows(conn, revision["id"]))
                revision["confirmed"] = sum(
                    current_positive(conn, task, decision) for decision in checked.values()
                )
            task["result"] = summary(task, revision, revision["confirmed"])
            if (
                status == "review"
                and task["confirmation_policy"] == "milestone"
                and not revision["closed_at"]
                and revision["confirmed"] == len(task["criteria"])
                and not completion_context_denial(task, revision)
            ):
                task["joint_milestone_ready"] = task["priority"] != "critical" or signed_is_current(
                    conn, task, revision["id"]
                )
            if status in {"review", "done"} and task["result"]["needs_review"]:
                task["execution"]["dependency_review_required"] |= bool(task["depends_on"])


def can_execute(task: dict, member: str, role: str) -> bool:
    return role == "teamlead" or (
        role == "member"
        and (
            task["assignee_membership_id"] == member
            or member in task["additional_assignee_membership_ids"]
        )
    )


def authorized_action(task: dict, member: str, role: str, action: str) -> bool:
    if action in LEAD_ACTIONS:
        return role == "teamlead"
    if action == "record_critical_review":
        return task["priority"] == "critical" and allowed(task, member, role, "record_review")
    if action in REVIEW_ACTIONS or action in {"create_result", "add_evidence", "record_review"}:
        return allowed(task, member, role, action)
    return can_execute(task, member, role)


def action_denial(task: dict, member: str, role: str, action: str) -> str | None:
    work_status = task["execution"]["work_status"]
    if not authorized_action(task, member, role, action):
        return "forbidden"
    if action in REVIEW_ACTIONS:
        return result_denial(task, action)
    if action == "add_blocker":
        return None if work_status in WORKING else "invalid_transition"
    if action == "resolve_blocker":
        return (
            None
            if any(b["source"] == "manual" for b in task["execution"]["blockers"])
            else ("blocker_not_active")
        )
    if work_status not in TRANSITIONS[action]:
        return "invalid_transition"
    if action == "start":
        if task["needs_assignment"]:
            return "task_needs_assignment"
        if task["impact"]["status"] != "unaffected":
            return "plan_task_needs_review"
        if task["unmet_dependency_ids"]:
            return "unmet_dependencies"
        if task["execution"]["blockers"]:
            return "task_blocked"
    return None


def availability_actions(task: dict, member: str, role: str) -> dict:
    results = {}
    for action in (*TRANSITIONS, "add_blocker", "resolve_blocker", *REVIEW_ACTIONS):
        code = action_denial(task, member, role, action)
        results[action] = {"allowed": code is None, "code": code}
    return results


def transition(record: dict, action: Action, reason: str | None) -> str:
    """Apply a previously authorized status command to the canonical working record."""
    previous = record["status"]
    if previous not in TRANSITIONS[action]:
        raise DomainError("invalid_transition", MESSAGES["invalid_transition"])
    if action in LEAD_ACTIONS and reason is None:
        raise DomainError("task_reason_required", MESSAGES["task_reason_required"], 422)
    if action == "start":
        record["status"] = "in_progress"
        return "started"
    if action == "defer":
        record.update(status="deferred", deferred_from=previous)
        return "deferred"
    if action == "cancel":
        record.update(status="canceled", canceled_from=previous)
        return "canceled"
    field = "deferred_from" if previous == "deferred" else "canceled_from"
    target = record.get(field)
    if target not in WORKING and (previous != "canceled" or target != "deferred"):
        raise DomainError("task_restore_state_unknown", "Предыдущее рабочее состояние неизвестно.")
    record["status"] = record.pop(field)
    return "restored"


def add_blocker(conn: Connection, task: dict, body: BlockerWrite, actor: str, at: str) -> str:
    subject = str(body.related_task_id) if body.related_task_id else None
    if subject and (
        subject == task["id"]
        or not conn.execute(
            "SELECT 1 FROM plan_tasks WHERE task_id=? AND project_id=? AND plan_id=?",
            (subject, task["project_id"], task["plan_id"]),
        ).fetchone()
    ):
        raise DomainError(
            "invalid_related_task", "Выберите другую задачу этого рабочего плана.", 422
        )
    blocker_id = str(uuid4())
    conn.execute(
        """INSERT INTO task_blockers
           (id,project_id,plan_id,task_id,kind,description,related_task_id,author_id,created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            blocker_id,
            task["project_id"],
            task["plan_id"],
            task["id"],
            body.kind,
            body.description,
            subject,
            actor,
            at,
        ),
    )
    return blocker_id


def resolve_blocker(
    conn: Connection, task: dict, blocker_id: str, actor: str, reason: str, at: str
) -> None:
    if any(
        b["id"] == blocker_id and b["source"] == "server" for b in task["execution"]["blockers"]
    ):
        raise DomainError("blocker_server_managed", "Устраните причину серверной блокировки.")
    changed = conn.execute(
        """UPDATE task_blockers SET resolved_by=?,resolved_at=?,resolution=?
           WHERE project_id=? AND task_id=? AND id=? AND resolved_at IS NULL
           RETURNING id""",
        (actor, at, reason, task["project_id"], task["id"], blocker_id),
    ).fetchone()
    if changed:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 22:
            _invalidate_resolved_discussion_proposals(conn, task["project_id"], blocker_id)
        return
    if conn.execute(
        "SELECT 1 FROM task_blockers WHERE project_id=? AND task_id=? AND id=?",
        (task["project_id"], task["id"], blocker_id),
    ).fetchone():
        raise DomainError("blocker_not_active", "Блокировка уже устранена.")
    raise not_found("Причина блокировки")


def _invalidate_resolved_discussion_proposals(conn: Connection, project: str, blocker: str) -> None:
    identity = identity_table(conn, project)
    conn.execute(
        f"""UPDATE discussion_proposals SET state='stale',version=version+1
            WHERE project_id=? AND kind IN ('create','reopen') AND state='pending'
              AND issue_id IN (
                  SELECT i.id FROM {identity} i JOIN {identity} root
                  ON root.project_id=i.project_id AND root.episode_id=i.episode_id
                  WHERE root.id=? AND NOT EXISTS (
                      SELECT 1 FROM {identity} siblings JOIN task_blockers b ON b.id=siblings.id
                      WHERE siblings.episode_id=i.episode_id AND siblings.project_id=i.project_id
                        AND b.resolved_at IS NULL
                  )
              )""",
        (project, blocker),
    )


def observe_problem(
    conn: Connection,
    task: dict,
    episode: str,
    command: ProblemObservation,
    actor: str,
    at: str,
) -> tuple[str, str]:
    project = task["project_id"]
    identity = identity_table(conn, project)
    prior = conn.execute(
        f"""SELECT b.kind,b.related_task_id,i.canonical_id,i.episode_id
           FROM task_blockers b JOIN {identity} i ON i.id=b.id
           WHERE b.id=? AND b.project_id=? AND b.task_id=? AND b.plan_id=?""",
        (episode, project, task["id"], task["plan_id"]),
    ).fetchone()
    if prior is None:
        raise not_found("Рабочая проблема")
    kind, related, canonical, effective_episode = prior
    active = conn.execute(
        f"""SELECT DISTINCT i.episode_id FROM {identity} i
            JOIN task_blockers b ON b.id=i.id
            WHERE i.project_id=? AND i.canonical_id=? AND b.resolved_at IS NULL""",
        (project, canonical),
    ).fetchall()
    if command.relationship == "same_episode":
        if not any(row[0] == effective_episode for row in active):
            raise DomainError("blocker_not_active", "Эпизод уже устранён.")
        return "blocker_observed", episode
    if active:
        raise DomainError("episode_still_open", "Эта проблема ещё не устранена.")
    if conn.execute(
        f"""SELECT 1 FROM problem_recurrences r JOIN {identity} i ON i.id=r.previous_id
            WHERE i.project_id=? AND i.episode_id=?""",
        (project, effective_episode),
    ).fetchone():
        raise DomainError("episode_superseded", "Для проблемы уже зарегистрирован новый эпизод.")
    if command.relationship == "corrected_resolution":
        conn.execute(
            """UPDATE task_blockers SET resolved_by=NULL,resolved_at=NULL,resolution=NULL
               WHERE project_id=? AND id=?""",
            (project, episode),
        )
        return "blocker_reopened", episode
    next_episode = add_blocker(
        conn,
        task,
        BlockerWrite(
            expected_version=command.expected_version,
            kind=kind,
            description=command.observation,
            related_task_id=related,
        ),
        actor,
        at,
    )
    conn.execute(
        "INSERT INTO problem_recurrences VALUES (?,?,?)",
        (next_episode, canonical, effective_episode),
    )
    return "blocker_recurred", next_episode


def record_task_change(
    repo: Repository,
    record: dict,
    actor: str,
    kind: str,
    at: str,
    *,
    previous_work_status: str,
    reason: str | None,
    links: list[dict],
    previous_status: str | None = None,
    new_status: str | None = None,
) -> None:
    record["version"] += 1
    record["updated_at"] = at
    event = {
        "kind": kind,
        "actor_id": actor,
        "at": at,
        "version": record["version"],
        "previous_work_status": previous_work_status,
        "new_work_status": record["status"],
        "reason": reason,
        "links": links,
    }
    if previous_status is not None:
        event.update(previous_status=previous_status, new_status=new_status)
    record["history"].append(event)
    repo.save("tasks", record)
    record_event(
        repo.connection,
        record["project_id"],
        actor,
        "plan_task_" + kind,
        task_id=record["id"],
        version=record["version"],
        previous_work_status=previous_work_status,
        new_work_status=record["status"],
        links=links,
    )
