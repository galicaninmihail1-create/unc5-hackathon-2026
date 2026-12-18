"""Source-specific facts for defense packages, practice and the final record."""

import json

from backend.ai.hako_context import select_fields
from backend.database.launch import effective_case_id, latest, stages
from backend.services import task_results, technical_state


def concept(selection):
    if selection:
        for record in selection["data"]["concepts"]:
            if record["id"] == selection["data"]["selected_id"]:
                return select_fields(
                    record, ("id", "name", "idea", "scenario", "value", "constraints", "solution")
                ) | {"revision_id": selection["id"], "reason": selection["reason"] or None}
    return None


def decisions(conn, project, task_ids=None):
    """Only accepted project work. Never copy deliberations, disputes or private requests."""
    output = []
    for identifier, kind, payload, ref in conn.execute(
        """SELECT id,kind,payload,result_ref FROM governance_proposals
           WHERE project_id=? AND status='accepted' AND kind IN (
           'requirements','concept','roles','roles_reconfirm','passport','architecture',
           'plan','replan','responsibility','submit_project') ORDER BY rowid""",
        (project,),
    ):
        data = json.loads(payload)
        links = {entry["task_id"] for entry in data.get("changes", []) if "task_id" in entry}
        if tid := data.get("task_id"):
            links.add(tid)
        if task_ids is not None and not links & task_ids:
            continue
        output.append(
            {
                "decision_id": identifier,
                "kind": kind,
                "result_ref": ref,
                "task_ids": sorted(links if task_ids is None else links & task_ids),
                "reason": data.get("reason"),
            }
        )
    return output


def _evidence(conn, project, results):
    rows = []
    for result in results:
        identifier = result["result_id"]
        reviews = task_results.effective_reviews(task_results.review_rows(conn, identifier))
        revision = task_results.revision_for(conn, project, identifier)
        statement = json.loads(revision["report"])
        # Exact material ids rather than raw attachments, private verification logs or URLs.
        reviews_ = [
            select_fields(
                review,
                (
                    "id",
                    "criterion_id",
                    "evidence_ids",
                    "method",
                    "limitations",
                    "verification_kind",
                ),
            )
            for review in reviews.values()
            if review["decision"] == "confirmed"
        ]
        rows.append(
            {
                **result,
                "checks": reviews_,
                "participant_report": select_fields(
                    statement, ("summary", "limitations", "checks", "issues")
                ),
            }
        )
    return rows


def architecture(conn, project, task_ids, results, team):
    items = {row["id"]: row for row in technical_state.current_resources(conn, project)}
    contracts, bindings = technical_state.task_technical_basis(conn, project)
    related = set()
    for task in task_ids:
        related.update(contracts.get(task, ()))
    for result in results:
        material, current = bindings.get(result["result_id"], ({}, False))
        if current:
            for field in technical_state.VERSION_LINKS:
                related.update(material.get(field, ()))
    for entry in items.values():
        if entry["kind"] in {"component", "scenario"} and task_ids.intersection(
            entry["data"].get("task_ids", ())
        ):
            related.add(entry["id"])
    current = []
    for ref, entry in items.items():
        kind = entry["kind"]
        if kind not in {"workspace", "component", "contract", "scenario", "artifact"}:
            continue
        if not team and kind != "workspace" and ref not in related:
            continue
        data = entry["data"]
        if not technical_state.version_links_current(data, items):
            continue
        current.append(
            {
                "revision_id": ref,
                "kind": kind,
                "version": entry["version"],
                **select_fields(
                    data,
                    (
                        "name",
                        "description",
                        "stack",
                        "limitations",
                        "decisions",
                        "responsibilities",
                        "expected_result",
                        "compatibility_notes",
                        "fallback_demo",
                    ),
                ),
            }
        )
    return current


def briefing(conn, project, selected, tasks, recipient):
    _, _, chosen, roles, passport = stages(conn, project)
    idea = concept(chosen)
    if idea:
        idea["status"] = "current"
    else:
        # A changed roster can invalidate launch stages without erasing the approved
        # concept of the same case. Keep its provenance explicit for newly admitted readers.
        historical = latest(conn, project, "concepts", state="approved")
        if historical and historical["case_version_id"] == effective_case_id(conn, project):
            idea = concept(historical)
            if idea:
                idea["status"] = "requires_reconfirmation"
    ids = {t["id"] for t in tasks}
    role = None
    if recipient and roles:
        for assignment in roles["data"]["assignments"]:
            if assignment["membership_id"] == recipient:
                role = select_fields(
                    assignment, ("primary", "additional", "responsibilities", "deliverables")
                ) | {"revision_id": roles["id"]}
                break
    return {
        "case_version_id": effective_case_id(conn, project),
        "concept": idea,
        "responsibility": role,
        "decisions": decisions(conn, project, ids if recipient else None),
        "evidence": _evidence(conn, project, selected["results"]),
        "architecture": architecture(conn, project, ids, selected["results"], recipient is None),
        "constraints": select_fields(
            passport["data"], ("delivery_format", "evidence_limits", "excluded_features")
        )
        if passport
        else {},
        "assignments": [
            select_fields(
                t,
                (
                    "id",
                    "direction",
                    "assignee_membership_id",
                    "additional_assignee_membership_ids",
                    "assignment_version",
                    "criteria",
                    "verification_method",
                ),
            )
            for t in tasks
        ],
    }


def prompts(selected, brief):
    groups = [[], [], [], [], []]
    if idea := brief.get("concept"):
        groups[0].append(
            {
                "text": f"Как демо «{idea['name']}» показывает решение проблемы пользователя?"
                if idea["status"] == "current"
                else "Какую часть исходной концепции нужно пересогласовать?",
                "source_id": idea["revision_id"],
                "source_kind": "concept",
            }
        )
    for row in sorted(
        selected["requirements"], key=lambda r: (not r["mandatory"], r["state"] == "confirmed")
    ):
        need = "Как подтвердить" if row["state"] != "confirmed" else "Как повторить проверку"
        groups[1].append(
            {
                "text": f"{need} требования «{row['description'][:240]}» на демонстрации?",
                "requirement_id": row["requirement_id"],
            }
        )
    for row in selected["results"]:
        groups[2].append(
            {
                "text": f"Как повторить проверку «{row['title']}» с учётом ограничений?",
                "result_id": row["result_id"],
            }
        )
    for row in brief["architecture"]:
        groups[3].append(
            {
                "text": f"Почему для «{row['name']}» выбрано это решение и каковы его ограничения?",
                "source_id": row["revision_id"],
                "source_kind": "technical",
            }
        )
    for task in selected["tasks"]:
        groups[4].append(
            {
                "text": f"Что проверено по задаче «{task['title']}», а что пока не готово?",
                "source_id": task["id"],
                "source_kind": "task",
            }
        )
    if not any(groups):
        return [{"text": "Как продемонстрировать цель проекта и обозначить пределы проверки?"}]
    # Keep one representative from each available topic within the published index range.
    result = []
    for index in range(max(map(len, groups))):
        for entries in groups:
            if index < len(entries):
                result.append(entries[index])
                if len(result) == 20:
                    return result
    return result


def question_context(package, question):
    """One current topic and its facts, without past personal conversations."""
    brief = package["brief"]
    source = question.get("source_id")
    relevant = next(
        (
            x
            for x in package["requirements"]
            if x["requirement_id"] == question.get("requirement_id")
        ),
        None,
    )
    implementation = next(
        (x for x in brief["evidence"] if x["result_id"] == question.get("result_id")), None
    )
    task = next(
        (x for x in package["tasks"] if x["id"] in (source, (implementation or {}).get("task_id"))),
        None,
    )
    return {
        "question": question,
        "case_version_id": brief["case_version_id"],
        "concept": brief["concept"],
        "constraints": brief["constraints"],
        "requirement": relevant,
        "technical": next((x for x in brief["architecture"] if x["revision_id"] == source), None),
        "task": task,
        "verified_result": implementation,
        "evidence": package["results"],
        "confirmed_readiness": package["confirmed_readiness"],
        "jury_prediction": False,
    }
