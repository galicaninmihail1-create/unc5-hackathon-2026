"""Input selection, freshness and the critical completion gate."""

import hashlib
import json
from sqlite3 import Connection
from uuid import uuid4

from backend.ai.case_analysis import MAX_CONTEXT
from backend.ai.hako_context import restricted_text, select_fields
from backend.api.verification_models import CriticalHumanReview
from backend.config import Settings
from backend.database.hako import authority_version, daily_reserved_calls
from backend.database.membership import active_role
from backend.database.store import encode
from backend.services.errors import DomainError
from backend.services.governance_policy import can_prepare
from backend.services.task_results import (
    allowed,
    current_positive,
    effective_reviews,
    evidence_rows,
    evidence_usable,
    independent_reviewer,
    review_rows,
)


def safe_excerpt(value: str, limit: int) -> str:
    if restricted_text(value):
        return ""
    return value[:limit]


def review_material(conn: Connection, revision: str) -> list[dict]:
    selected = []
    remaining = 12000
    for row in evidence_rows(conn, revision):
        material = json.loads(row["material"])
        text = material.get("text") or ""
        fragment = safe_excerpt(text, min(remaining, 1000)) if evidence_usable(material) else ""
        remaining -= len(fragment)
        selected.append(
            {
                "id": row["id"],
                "criterion_id": row["criterion_id"],
                "kind": material["kind"],
                "text_excerpt": fragment or None,
                "availability": "text_excerpt"
                if fragment
                else ("binary_not_analyzed" if material.get("sha256") else "content_not_available"),
                "truncated": bool(fragment) and len(fragment) < len(text),
            }
        )
    return selected


def input_for(
    conn: Connection, project: str, result: str, actor: str, *, task: dict | None = None
) -> tuple[dict, dict] | None:
    from backend.services.planning import _require_working_task
    from backend.services.task_results import revision_for

    if not can_prepare(conn, project, actor):
        return None
    try:
        revision = revision_for(conn, project, result)
        task = (
            task if task is not None else _require_working_task(conn, project, revision["task_id"])
        )
    except DomainError:
        return None
    execution = task["execution"]
    if (
        task["id"] != revision["task_id"]
        or task["priority"] != "critical"
        or execution["work_status"] not in {"review", "done"}
        or not task.get("current_result")
        or task["current_result"]["id"] != result
        or revision["closed_at"]
        or revision["submitted_context"] != task["result_context"]
        or execution["blockers"]
        or not task["result_basis"]["case_version_id"]
    ):
        return None
    report = json.loads(revision["report"])
    materials = review_material(conn, result)
    requirements = [
        item | {"description": safe_excerpt(item["description"], 2000)}
        for item in task["result_requirement_basis"]
    ]
    payload = {
        "project_id": project,
        "task_id": task["id"],
        "result_id": result,
        "result_version": revision["version"],
        "criteria": [
            select_fields(item, ("id", "requirement_id", "goal"))
            | {"text": safe_excerpt(item["text"], 2000)}
            for item in task["criteria"]
        ],
        "requirements": requirements,
        "materials": materials,
        "summary": safe_excerpt(report["summary"], 4000),
        "reported_checks": [
            {
                "method": safe_excerpt(item["method"], 400),
                "outcome": safe_excerpt(item["outcome"], 400),
            }
            for item in report["checks"][:12]
        ],
        "limitations": [safe_excerpt(item, 600) for item in report["limitations"][:8]],
        "dependencies": task["result_parent_versions"],
    }
    # Keep a versioned digest of the complete applicable evidence index, even
    # when only a bounded subset of the text is sent.
    material_ids = [row["id"] for row in evidence_rows(conn, result)]
    payload_text = encode(payload)
    versions = {
        "operation": "result_review",
        "case_version_id": task["result_basis"]["case_version_id"],
        "task_id": task["id"],
        "result_id": result,
        "result_version": revision["version"],
        "context": hashlib.sha256(
            encode([task["result_context"], material_ids, payload_text]).encode()
        ).hexdigest(),
        "authority_revision": authority_version(conn, project),
        "instruction_version": "critical-result-2.2.1",
        "schema_version": "critical-result-2.2.1",
    }
    return versions, payload


def prompt_context(payload: dict) -> tuple[str, dict]:
    encoded = encode({"untrusted_project": payload})
    if len(encoded) > MAX_CONTEXT:
        raise DomainError("ai_context_too_large", "Данные превышают бюджет анализа.", 413)
    return encoded, payload | {"operation": "result_review"}


def lookup_state(
    conn: Connection,
    project: str,
    revision: str,
    settings: Settings,
    clock: float,
    *,
    task: dict | None = None,
) -> dict:
    from backend.services.external_processing import current_receipt
    from backend.services.hako_jobs import ACTIVE, fresh

    cursor = conn.execute(
        """SELECT j.*, p.id AS proposal, p.result AS assessment
           FROM ai_jobs j LEFT JOIN ai_proposals p ON p.job_id=j.id
           WHERE j.project_id=? AND j.operation='result_review'
           AND json_extract(j.input,'$.result_id')=? ORDER BY j.rowid DESC LIMIT 1""",
        (project, revision),
    )
    row = cursor.fetchone()
    job = dict(zip([column[0] for column in cursor.description], row, strict=True)) if row else None
    if job and not current_receipt(conn, job["id"]):
        # A refused external assessment is no longer available. A fresh documented
        # human check can still proceed without reauthorizing the provider.
        return {"state": "unavailable", "error_code": "ai_unavailable"}
    base = (
        {}
        if not job
        else {
            "job_id": job["id"],
            "proposal_id": job["proposal"],
            "error_code": job["error_code"],
        }
    )
    if job and fresh(conn, job, settings, task=task):
        if job["state"] == "succeeded" and job["assessment"]:
            return base | {"state": "completed", "result": json.loads(job["assessment"])}
        if job["state"] in ACTIVE and settings.case_ai_available():
            return base | {"state": "pending"}
        if job["state"] == "failed":
            state = "invalid" if job["error_code"] == "ai_response_invalid" else "unavailable"
            return base | {"state": state}
    if not settings.case_ai_available():
        return base | {"state": "unavailable", "error_code": "ai_disabled"}
    if daily_reserved_calls(conn, clock, project_only=True) >= settings.hako_daily_requests:
        return base | {"state": "unavailable", "error_code": "ai_budget_exhausted"}
    materials = review_material(conn, revision)
    if not any(item["text_excerpt"] for item in materials) and any(
        item["availability"] == "binary_not_analyzed" for item in materials
    ):
        return base | {"state": "unavailable", "error_code": "ai_format_unavailable"}
    if job:
        return base | {"state": "canceled" if job["state"] == "canceled" else "stale"}
    return {"state": "not_requested"}


def verify_gate(
    conn: Connection,
    task: dict,
    revision: dict,
    decision: CriticalHumanReview | None,
    settings: Settings,
    clock: float,
) -> dict:
    state = lookup_state(conn, task["project_id"], revision["id"], settings, clock)
    if decision is None:
        raise DomainError("critical_review_required", "Укажите основание критической проверки.")
    if state["state"] == "completed":
        required = {
            finding["criterion_id"]
            for finding in state["result"]["findings"]
            if finding["disposition"] != "consistent"
        }
        if (
            str(decision.proposal_id) != state["proposal_id"]
            or required != {str(criterion) for criterion in decision.addressed_findings}
            or decision.manual_reason
        ):
            raise DomainError("critical_findings_unaddressed", "Рассмотрите все замечания Hako.")
    elif state["state"] in {"unavailable", "invalid"}:
        if not decision.manual_reason or decision.proposal_id or decision.addressed_findings:
            raise DomainError("critical_manual_reason_required", "Обоснуйте ручную проверку.")
    else:
        raise DomainError("critical_review_required", "Дождитесь актуальной проверки Hako.")
    decisions = effective_reviews(review_rows(conn, revision["id"]))
    if any(
        (
            decisions.get(criterion["id"], {}).get("verification_kind") != "documented_check"
            or not current_positive(conn, task, decisions[criterion["id"]])
        )
        for criterion in task["criteria"]
    ):
        raise DomainError(
            "documented_check_required", "Подтвердите фактическую проверку критериев."
        )
    return decision.model_dump(mode="json", include=set(CriticalHumanReview.model_fields)) | {
        "ai_state": state["state"],
        "ai_error_code": state.get("error_code"),
        "independent_ai_review": state["state"] == "completed",
    }


def signed_review(conn: Connection, project: str, revision: str) -> dict | None:
    cursor = conn.execute(
        """SELECT id,actor_id,membership_id,created_at,decision FROM critical_review_decisions
           WHERE project_id=? AND revision_id=? ORDER BY rowid DESC LIMIT 1""",
        (project, revision),
    )
    row = cursor.fetchone()
    if row is None:
        return None
    id_, actor, member, at, raw = row
    decision = json.loads(raw)
    if decision.get("independent_ai_review"):
        from backend.services.external_processing import current_receipt

        job = conn.execute(
            """SELECT j.id FROM ai_proposals p JOIN ai_jobs j ON j.id=p.job_id
               WHERE p.project_id=? AND p.id=? AND j.project_id=p.project_id
               AND j.operation='result_review' AND json_extract(j.input,'$.result_id')=?""",
            (project, decision.get("proposal_id"), revision),
        ).fetchone()
        if not job or not current_receipt(conn, job[0]):
            return None
    return {
        "id": id_,
        "actor_id": actor,
        "membership_id": member,
        "created_at": at,
        "decision": decision,
    }


def signed_snapshot(conn: Connection, task: dict, revision: str) -> str:
    decisions = effective_reviews(review_rows(conn, revision))
    return hashlib.sha256(
        encode(
            [
                task["result_context"],
                [row["id"] for row in evidence_rows(conn, revision)],
                sorted(decision["id"] for decision in decisions.values()),
            ]
        ).encode()
    ).hexdigest()


def signed_is_current(conn: Connection, task: dict, revision: str) -> bool:
    signed = signed_review(conn, task["project_id"], revision)
    if not signed:
        return False
    role = active_role(conn, task["project_id"], signed["actor_id"])
    if not role or not allowed(task, signed["membership_id"], role, "record_review"):
        return False
    decision = signed["decision"]
    if decision.get("snapshot") != signed_snapshot(conn, task, revision):
        return False
    if not decision["independent_ai_review"]:
        return True
    initiator = conn.execute(
        """SELECT j.actor_id FROM ai_proposals p JOIN ai_jobs j ON j.id=p.job_id
           WHERE p.project_id=? AND p.id=? AND j.state='succeeded'""",
        (task["project_id"], decision["proposal_id"]),
    ).fetchone()
    return bool(initiator and can_prepare(conn, task["project_id"], initiator[0]))


def sign_review(
    conn: Connection,
    task: dict,
    revision: dict,
    actor: str,
    member: str,
    at: str,
    decision: CriticalHumanReview,
    settings: Settings,
    clock: float,
) -> str:
    verified = verify_gate(conn, task, revision, decision, settings, clock)
    id_ = str(uuid4())
    verified["independent_human_review"] = independent_reviewer(task, member, revision)
    verified["snapshot"] = signed_snapshot(conn, task, revision["id"])
    conn.execute(
        """INSERT INTO critical_review_decisions
           (id,revision_id,project_id,actor_id,membership_id,created_at,decision)
           VALUES (?,?,?,?,?,?,?)""",
        (id_, revision["id"], task["project_id"], actor, member, at, encode(verified)),
    )
    return id_


def validate_signed(conn: Connection, task: dict, revision: dict) -> None:
    if not signed_is_current(conn, task, revision["id"]):
        raise DomainError(
            "critical_review_required", "Нужно актуальное решение критического проверяющего."
        )
