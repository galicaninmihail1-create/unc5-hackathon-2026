"""Personal adaptation based on self-reports and current task evidence."""

import re
from sqlite3 import Connection
from unicodedata import normalize

from backend.ai.hako_context import restricted_text
from backend.ai.hako_conversation import Member, SourceRef
from backend.ai.hako_tools import resolve_tool
from backend.api.lobby_models import SkillProfile
from backend.services.errors import not_found
from backend.services.hako_diagnostics import recent_attempts
from backend.services.task_execution import can_execute, manual_blockers

_NEXT_STEP = {
    "dependency": "Проверь, какой подтверждённый результат предпосылки нужен.",
    "assignment": "Уточни, кто сейчас отвечает за задачу.",
    "plan_review": "Сверь задачу с актуальным планом и требованиями.",
    "technical_context": "Сверь действующий технический контракт с основанием результата.",
}


def declared_profile(conn: Connection, member: Member, request: str) -> tuple[int | None, dict]:
    """Project only deliberately entered profile fields, without free-form restrictions."""
    row = conn.execute(
        """SELECT s.version,s.data FROM skill_profiles s
           JOIN project_memberships m ON m.id=s.membership_id
           WHERE m.project_id=? AND m.id=? AND m.state='active'""",
        (str(member.project_id), str(member.membership_id)),
    ).fetchone()
    if row is None:
        return None, {}
    profile = SkillProfile.model_validate_json(row[1])
    declared = {}
    if profile.technical_level is not None:
        declared["technical_experience"] = {"kind": "declared", "level": profile.technical_level}
    tools = sorted(
        {
            identifier
            for name in (*profile.development_tools, *profile.design_tools)
            if (identifier := resolve_tool(name)) is not None
        }
    )
    if tools:
        declared["tools"] = [
            {"id": identifier, "kind": "declared", "availability": "unknown"}
            for identifier in tools
        ]
    question = normalize("NFKC", request).casefold()
    names = {normalize("NFKC", item).casefold() for item in profile.programming_languages}
    languages = [
        {"name": name, "kind": "declared"}
        for name in sorted(names)
        if not restricted_text(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", question)
    ]
    if languages:
        declared["languages"] = languages
    return (row[0], declared) if declared else (None, {})


def competence(conn: Connection, project: str, member: str, role: str, task_id: str) -> dict:
    from backend.database.planning import basis, plan_version
    from backend.services.planning import _review_tasks, confirmed_directions

    plan = plan_version(conn, project, state="approved")
    if plan is None or role == "mentor":
        raise not_found("Задача рабочего плана")
    tasks, _ = _review_tasks(conn, project, plan, basis(conn, project))
    target = next((task for task in tasks if task["id"] == task_id), None)
    if target is None:
        raise not_found("Задача рабочего плана")
    direction = target["direction"]
    normalized = normalize("NFKC", direction).strip().casefold()
    references = confirmed_directions(
        conn,
        [
            task
            for task in tasks
            if normalize("NFKC", task["direction"]).strip().casefold() == normalized
        ],
        member,
    )
    row = conn.execute(
        "SELECT data FROM skill_profiles WHERE membership_id=?", (member,)
    ).fetchone()
    profile = SkillProfile.model_validate_json(row[0]) if row else None
    interest = profile is not None and any(
        normalize("NFKC", item).strip().casefold() == normalized
        for item in profile.preferred_directions
    )
    return {
        "direction": direction,
        "declared_interest": True if interest else None,
        "confirmed_work": references[:5],
        "observation": {
            "basis": "hypothesis",
            "next_step": "offer_checklist" if references else "ask_preferred_depth",
        },
    }


def task_diagnosis(
    conn: Connection,
    member: Member,
    role: str,
    epoch: int,
    task_ref: SourceRef,
) -> dict | None:
    """Derive a next check from existing task state. Project blockers are not skill evidence."""
    from backend.services.planning import _require_working_task

    project, task_id = str(member.project_id), str(task_ref.object_id)
    task = _require_working_task(conn, project, task_id)
    if not can_execute(task, str(member.membership_id), role):
        return None
    active = task["execution"]["blockers"]
    past = manual_blockers(conn, project, task_id=task_id, active_only=False)
    resolved_kinds = sorted({row["kind"] for row in past if row["state"] == "resolved"})
    attempts = recent_attempts(
        conn, project, str(member.membership_id), epoch, task_id, task["plan_id"]
    )
    if not active and not resolved_kinds and not attempts:
        return None
    kinds = sorted({row["kind"] for row in active})
    checks = [
        {"kind": kind, "next_check": _NEXT_STEP[kind]} for kind in kinds if kind in _NEXT_STEP
    ]
    if active and any(row["source"] == "manual" for row in active):
        checks.append(
            {
                "kind": "reported_blocker",
                "next_check": "Уточни наблюдаемый симптом и последнюю воспроизводимую проверку.",
            }
        )
    return {
        "work_state": task["status"],
        "urgency": "high" if active and task["priority"] == "critical" else "normal",
        "help_strategy": "verify_resolution" if resolved_kinds and not active else "investigate",
        "active_blockers": [
            {"kind": kind, "basis": origin}
            for kind, origin in sorted({(row["kind"], row["source"]) for row in active})
        ],
        "resolved_blocker_kinds": resolved_kinds,
        "suggested_checks": checks,
        "reported_attempts": attempts,
    }
