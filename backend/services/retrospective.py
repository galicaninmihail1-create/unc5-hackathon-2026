"""An immutable record of project-visible facts, separately attributed statements and advice."""

import json

from backend.ai.hako_context import restricted_text, select_fields
from backend.database.launch import latest
from backend.services import defense_material, mentor_feedback


def _initial(conn, project):
    version = conn.execute(
        """SELECT min(version) FROM launch_versions
           WHERE project_id=? AND kind='concepts' AND state='approved'""",
        (project,),
    ).fetchone()[0]
    if version is not None:
        return defense_material.concept(
            latest(conn, project, "concepts", state="approved", version=version)
        )
    return None


def _decisions(conn, project, requirements):
    result = [
        {"source": "approval", "source_id": ref, "kind": kind, "target_ids": []}
        for ref, kind in conn.execute(
            """SELECT id,kind FROM launch_versions WHERE project_id=? AND state='approved'
               UNION ALL SELECT id,'plan' FROM plan_versions WHERE project_id=? AND state='approved'
               UNION ALL SELECT id,'requirements' FROM requirement_revisions
                         WHERE project_id=? AND kind='approved'
               ORDER BY 1""",
            (project,) * 3,
        )
    ]
    # Include the decision and affected work, not the participants' reasons or votes.
    result.extend(
        {
            "source": "governance",
            "source_id": item["decision_id"],
            "kind": item["kind"],
            "target_ids": item["task_ids"],
        }
        for item in defense_material.decisions(conn, project)
    )
    result.extend(
        {
            "source": "verification",
            "source_id": r["decision_id"],
            "kind": "requirement",
            "target_ids": [r["requirement_id"]],
        }
        for r in requirements
        if r["decision_id"]
    )
    result.extend(
        {"source": "verification", "source_id": ref, "kind": "milestone", "target_ids": [point]}
        for ref, point in conn.execute(
            "SELECT id,milestone_id FROM milestone_confirmations WHERE project_id=? ORDER BY rowid",
            (project,),
        )
    )
    return result


def _work(conn, project, confirmed):
    contributions, received = [], []
    for task, result, person, record, kind in conn.execute(
        """SELECT task_id,id,author_membership_id,id,'submitted'
             FROM task_result_revisions WHERE project_id=? AND submitted_at IS NOT NULL
           UNION ALL SELECT r.task_id,r.id,c.reviewer_membership_id,c.id,'reviewed'
             FROM task_criterion_reviews c JOIN task_result_revisions r ON c.revision_id=r.id
             WHERE c.project_id=? ORDER BY 1,2,4""",
        (project, project),
    ):
        contributions.append(
            {
                "membership_id": person,
                "task_id": task,
                "result_id": result,
                "source_id": record,
                "activity": kind,
                "result_confirmed": result in confirmed,
            }
        )
    for ref, task, decision in conn.execute(
        """SELECT c.id,r.task_id,c.decision FROM task_criterion_reviews c
           JOIN task_result_revisions r ON c.revision_id=r.id WHERE c.project_id=?
           ORDER BY c.rowid""",
        (project,),
    ):
        review = json.loads(decision)
        text = review.get("reason")
        received.append(
            {
                "source": "criterion_review",
                "source_id": ref,
                "subject": "task",
                "target": task,
                "kind": review["decision"],
                "text": text if text and not restricted_text(text) else None,
            }
        )
    return contributions, received


def _suggest(source, ref, text):
    return {"source": source, "source_id": ref, "text": text}


def collect(conn, project, snapshot):
    idea = _initial(conn, project)
    requirements = snapshot["requirements"]
    obstacles = [
        {"task_id": task, "blocker_id": ref, "kind": kind, "created_at": at, "resolved_at": end}
        for task, ref, kind, at, end in conn.execute(
            """SELECT task_id,id,kind,created_at,resolved_at FROM task_blockers
               WHERE project_id=? ORDER BY rowid""",
            (project,),
        )
    ]
    tasks = snapshot["tasks"]
    pending = [t["id"] for t in tasks if t["status"] not in {"done", "canceled"}]
    recorded, feedback = _work(conn, project, {r["result_id"] for r in snapshot["results"]})
    advice = []
    suggestions = [
        _suggest(
            "blocker",
            r["blocker_id"],
            "Уточнить причину и согласовать следующий шаг с ответственными.",
        )
        for r in obstacles
        if not r["resolved_at"]
    ]
    suggestions.extend(
        _suggest(
            "unconfirmed_requirement",
            r["requirement_id"],
            "Уточнить критерий и получить проверяемое свидетельство.",
        )
        for r in requirements
        if r["state"] != "confirmed" and r["mandatory"]
    )
    suggestions.extend(
        _suggest("open_task", tid, "При продолжении сверить актуальность незавершённой задачи.")
        for tid in pending
    )
    for row in mentor_feedback.rows(conn, project):
        item = {
            "source": "shared_mentor_note",
            "source_id": row["id"],
            "version": row["version"],
            "subject": row["subject"],
            "target": row["target"],
            "text": row["text"],
            "kind": row["kind"],
            "state": row["state"],
        }
        feedback.append(item)
        if row["kind"] == "recommendation":
            advice.append(item)
        if row["state"] == "needs_decision":
            suggestions.append(
                _suggest(
                    "unresolved_feedback", row["id"], "Согласовать решение по рабочему замечанию."
                )
            )
    return {
        "original_concept": select_fields(idea, ("id", "name", "idea")) if idea else None,
        "original_concept_revision_id": idea["revision_id"] if idea else None,
        "confirmed_requirement_ids": [
            r["requirement_id"] for r in requirements if r["state"] == "confirmed"
        ],
        "completed_task_ids": [t["id"] for t in tasks if t["status"] == "done"],
        "unfinished_task_ids": pending,
        "canceled_task_ids": [t["id"] for t in tasks if t["status"] == "canceled"],
        "obstacles": obstacles,
        "decisions": _decisions(conn, project, requirements),
        "contributions": recorded,
        "contributions_limit": "Перечислены зарегистрированные действия. "
        "Они не дают полной оценки вклада человека.",
        "mentor_recommendations": advice,
        "received_feedback": feedback,
        "recommendations": suggestions,
        "unknown": [],
    }


def unknown(snapshot):
    facts = snapshot.get("retrospective")
    if facts is None:
        return
    missing = [
        key
        for key in (
            "original_concept",
            "mentor_recommendations",
            "received_feedback",
            "recommendations",
            "contributions",
        )
        if not facts[key]
    ]
    if snapshot.get("actual_result") is None:
        missing.append("actual_result")
    if facts.get("historical_snapshot_only"):
        missing.extend(["obstacles", "decisions"])
    facts["unknown"] = missing


def declared(snapshot, identifier, body):
    facts = snapshot["retrospective"]
    facts["received_feedback"].extend(
        {
            "source": "team_statement",
            "source_id": identifier,
            "text": message,
            "kind": "reported_feedback",
        }
        for message in body.received_feedback
    )
    facts["recommendations"].extend(
        _suggest("human", identifier, text) for text in body.recommendations
    )
    if body.actual_result:
        snapshot["actual_result"] = {
            "source_id": identifier,
            "source": "human_statement",
            "text": body.actual_result,
        }
    unknown(snapshot)


def minimize(conn, project, snapshot):
    if conn.execute("PRAGMA user_version").fetchone()[0] < 27 or not (
        facts := snapshot.get("retrospective")
    ):
        return False
    deleted = {
        ref
        for (ref,) in conn.execute(
            """SELECT m.id FROM project_memberships m JOIN account_tombstones a
           ON a.user_id=m.user_id WHERE m.project_id=?""",
            (project,),
        )
    }
    changed = False
    for entry in facts["contributions"]:
        if entry["membership_id"] in deleted:
            entry["membership_id"] = None
            changed = True
    return changed


def historical(saved):
    """Populate only fields actually witnessed in a pre-v40 immutable snapshot."""
    tasks = saved["tasks"]
    saved["retrospective"] = {
        "historical_snapshot_only": True,
        "original_concept": None,
        "original_concept_revision_id": None,
        "confirmed_requirement_ids": [
            r["requirement_id"] for r in saved["requirements"] if r["state"] == "confirmed"
        ],
        "completed_task_ids": [t["id"] for t in tasks if t["status"] == "done"],
        "unfinished_task_ids": [t["id"] for t in tasks if t["status"] not in {"done", "canceled"}],
        "canceled_task_ids": [t["id"] for t in tasks if t["status"] == "canceled"],
        "obstacles": [],
        "decisions": [],
        "contributions": [],
        "contributions_limit": "Исторический срез не содержит сведений об авторстве.",
        "mentor_recommendations": [],
        "received_feedback": [],
        "recommendations": [],
        "unknown": [],
    }
    unknown(saved)


def markdown(snapshot, output):
    # Indentation keeps all user-supplied strings inert, including HTML, links and code fences.
    lines = ["# Итог проекта HAKAI", ""]

    def section(title, entries):
        lines.extend(["## " + title, ""])
        for entry in entries or ["Нет зафиксированных сведений"]:
            lines.extend("    " + part for part in entry.splitlines())
            lines.append("")

    facts = snapshot["retrospective"]
    idea = facts["original_concept"]
    section("Исходная концепция", [idea["name"], idea["idea"]] if idea else [])
    statements = [
        "Сдача подтверждена человеком" if snapshot["submission"] else "Сдача не зафиксирована",
        "Защита подтверждена человеком"
        if snapshot["defense"] == "confirmed_by_user"
        else "Защита не зафиксирована",
        "Готовность подтверждена"
        if snapshot["confirmed_readiness"] == "confirmed"
        else "Готовность не подтверждена",
    ]
    if result := snapshot.get("actual_result"):
        statements.append("Со слов команды — " + result["text"])
    else:
        statements.append("Итоговый результат неизвестен")
    section("Статус и результат", statements)
    section("Требования", [f"{r['state']} — {r['description']}" for r in snapshot["requirements"]])
    section("Задачи", [f"{t['status']} — {t['title']}" for t in snapshot["tasks"]])
    section("Учёт вклада", [facts["contributions_limit"]])
    section("Обратная связь", [r["text"] for r in facts["received_feedback"] if r.get("text")])
    section("Рекомендации на будущее", [r["text"] for r in facts["recommendations"]])
    section("Основания и версии", [output])
    return "\n".join(lines)
