"""WP4: живой HTTP smoke на замороженной базе.

Запускает настоящий uvicorn с временной SQLite, проходит основной P0-сценарий
через HTTP двумя независимыми сессиями и записывает evidence.

Что НЕ проверяется и остаётся NOT RUN:
- реальная модель GigaChat и качество ответов (запрещены реальные вызовы);
- браузерный E2E (frontend не подключён к auth/CSRF);
- нагрузочные границы команд и конкурентные операции.

Запуск:
    .venv/bin/python qa/harness/smoke_live.py
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "qa/evidence/SMOKE_LIVE.json"
CSRF = {"X-Hakai-CSRF": "1"}
PASSPHRASE = "qa smoke password 2026"
API = "/api/v1"

EVENT = {
    "team_name": "QA Smoke Team",
    "event_name": "QA Smoke Hackathon",
    "expected_participants": 2,
    "starts_at": "2026-12-20T12:00:00+05:00",
    "submission_deadline": "2026-12-21T12:00:00+05:00",
    "defense_at": "2026-12-21T13:00:00+05:00",
    "timezone": "Asia/Yekaterinburg",
    "constraints": "Single local demo",
}
BEGIN = datetime(2026, 12, 20, 7, tzinfo=UTC)
INTERVAL = {
    "start": (BEGIN + timedelta(hours=0)).isoformat(),
    "end": (BEGIN + timedelta(hours=2)).isoformat(),
}
SKILLS = {
    "hackathon_experience": "none",
    "technical_level": "none",
    "ai_experience": "none",
    "preferred_directions": ["backend"],
    "availability": [INTERVAL],
}
CASE_TEXT = "Deliver a README. Usability: 20% and 5 points."


class SmokeError(AssertionError):
    """Проверка не прошла."""


def expect(name: str, condition: bool, detail: Any) -> dict:
    if not condition:
        raise SmokeError(f"{name}: {detail}")
    return {"name": name, "status": "PASS", "detail": detail}


def error_code(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return body["error"].get("code")
    return None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_health(base: str, process: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeError("server_exited: " + log_path.read_text(encoding="utf-8")[-4000:])
        try:
            with httpx.Client(base_url=base, timeout=2) as probe:
                if probe.get(API + "/health").status_code == 200:
                    return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise SmokeError("server_timeout: health не ответил за 45 секунд")


def client(base: str, *, csrf: bool = True) -> httpx.Client:
    return httpx.Client(
        base_url=base,
        headers=CSRF if csrf else {},
        timeout=30,
        follow_redirects=False,
    )


def register(session: httpx.Client, username: str) -> dict:
    response = session.post(
        API + "/auth/register",
        json={"username": username, "password": PASSPHRASE, "display_name": username},
    )
    if response.status_code != 201:
        raise SmokeError(f"register {username}: {response.status_code} {response.text}")
    return response.json()


def create_project(session: httpx.Client, name: str) -> str:
    response = session.post(API + "/projects", json={"name": name})
    if response.status_code != 201:
        raise SmokeError(f"project {name}: {response.status_code} {response.text}")
    return API + "/projects/" + response.json()["id"]


def require(response: httpx.Response, status: int, name: str) -> httpx.Response:
    if response.status_code != status:
        raise SmokeError(f"{name}: {response.status_code} {response.text}")
    return response


def item(case: dict) -> dict:
    quote = CASE_TEXT
    start = case["text"].index(quote)
    return {
        "description": quote.rstrip("."),
        "category": "deliverable",
        "origin": "organizer",
        "mandatory": True,
        "source": {
            "case_version_id": case["id"],
            "quote": quote,
            "start": start,
            "end": start + len(quote),
        },
        "review_status": "confirmed",
    }


def assignment(member: dict, req: str) -> dict:
    return {
        "membership_id": member["id"],
        "primary": "Backend",
        "additional": ["QA"],
        "responsibilities": ["Implement API"],
        "deliverables": ["Verified endpoint"],
        "required_skills": ["Python"],
        "requirement_ids": [req],
        "rationale": "Alignment with preferred direction",
        "evidence_fields": ["preferred_directions"],
        "risks": ["Time to learn"],
    }


def option(req: str, name: str) -> dict:
    return {
        "name": name,
        "idea": "Coordinate work",
        "problem": "Lack of coordination",
        "audience": "Teams",
        "solution": "Manual workspace",
        "value": "Fewer missed steps",
        "scenario": "Read a task and verify progress",
        "mvp": [
            {
                "name": "README page " + name,
                "requirement_ids": [req],
                "verification": "Open README",
            }
        ],
        "coverage": [
            {"requirement_id": req, "approach": "Publish README", "verification": "Open it"}
        ],
        "competencies": ["Python"],
        "technologies": ["FastAPI"],
        "complexity": "low",
        "time_rationale": "Single screen in the available window",
        "critique": "Manual updates may lag",
        "assumptions": [{"statement": "Teams may use it", "check": "Interview after prototype"}],
    }


def minute(offset: int) -> str:
    return (BEGIN + timedelta(minutes=offset)).isoformat()


def window(start: int, end: int) -> dict:
    return {"start": minute(start), "end": minute(end)}


def task(key: str, assignee: str, req: str, start: int = 0, end: int = 30, **extra) -> dict:
    return {
        "local_id": key,
        "title": f"Work {key}",
        "description": "Publish checkable material",
        "goal": "Meet the stated requirement",
        "direction": "Backend",
        "phase": "development",
        "stage": "Delivery",
        "assignee_membership_id": assignee,
        "estimate_minutes": end - start,
        "work_intervals": [window(start, end)],
        "deadline": minute(end),
        "expected_result": f"Artifact {key}",
        "acceptance_criteria": ["Material can be read"],
        "requirement_ids": [req],
        "verification_method": "Open the saved artifact",
        "confirmation_policy": "criteria",
    } | extra


def plan_content(owner: str, reviewer: str, req: str) -> dict:
    return {
        "tasks": [
            task(
                "A",
                owner,
                req,
                priority="critical",
                confirmation_policy="reviewer",
                reviewer_membership_id=reviewer,
            ),
            task("B", owner, req, 30, 50, depends_on=["A"], milestone_id="demo"),
        ],
        "reservations": [
            {
                "kind": kind,
                "membership_id": owner,
                "window": window(start, start + 10),
                "reason": kind,
            }
            for start, kind in [
                (60, "integration"),
                (70, "testing"),
                (80, "submission"),
                (90, "demo_preparation"),
                (100, "contingency"),
            ]
        ],
        "milestones": [
            {
                "local_id": "demo",
                "title": "Demo",
                "phase": "testing",
                "goal": "Check the demo",
                "requirement_ids": [req],
                "readiness_criteria": ["Opens locally"],
                "expected_artifacts": ["README"],
                "verification_rules": "Follow README",
                "due_at": minute(55),
            }
        ],
    }


def technical_resource(kind: str, name: str, **details) -> dict:
    return {"kind": kind, "name": name, "description": f"QA technical scope for {name}"} | details


def technical_publish(
    session: httpx.Client,
    path: str,
    key: str,
    data: dict,
    *,
    resource: str | None = None,
    version: int = 0,
) -> dict:
    url = path + "/technical-workspace/resources"
    if resource:
        url += f"/{resource}/revisions"
    draft = require(
        session.post(
            url,
            headers={"Idempotency-Key": key},
            json={"expected_version": version, "reason": "QA technical review", "data": data},
        ),
        201,
        key + " draft",
    ).json()
    approved = require(
        session.post(
            path + "/technical-workspace/resources/" + draft["resource_id"] + "/approve",
            headers={"Idempotency-Key": key + "-approve"},
            json={
                "expected_version": draft["version"],
                "revision_id": draft["id"],
                "reason": "QA technical review",
            },
        ),
        200,
        key + " approve",
    ).json()
    return approved


def run_flow(base: str, checks: list[dict]) -> None:
    lead, member, mentor, outsider = (client(base) for _ in range(4))

    checks.append(
        expect(
            "health",
            client(base).get(API + "/health").status_code == 200,
            "GET /api/v1/health",
        )
    )
    anonymous = client(base, csrf=False)
    response = anonymous.get(API + "/projects")
    checks.append(
        expect(
            "auth_required",
            response.status_code == 401 and error_code(response) == "authentication_required",
            {"status": response.status_code, "code": error_code(response)},
        )
    )
    response = anonymous.post(
        API + "/auth/register", json={"username": "x", "password": PASSPHRASE}
    )
    checks.append(
        expect(
            "csrf_required",
            response.status_code == 403 and error_code(response) == "csrf_rejected",
            {"status": response.status_code, "code": error_code(response)},
        )
    )

    for session, name in (
        (lead, "lead"),
        (member, "member"),
        (mentor, "mentor"),
        (outsider, "outsider"),
    ):
        register(session, name)

    response = lead.post(API + "/projects", json={"name": "QA Smoke Team"})
    checks.append(expect("project_create", response.status_code == 201, response.status_code))
    path = API + "/projects/" + response.json()["id"]

    solo = lead.post(API + "/projects", json={"name": "Solo without event"})
    solo_body = solo.json()
    event = solo_body["event"]
    invented = {key: value for key, value in event.items() if value not in {None, ""}}
    checks.append(
        expect(
            "no_invented_deadline",
            solo.status_code == 201 and solo_body["event_version"] == 0 and not invented,
            {
                "status": solo.status_code,
                "event_version": solo_body["event_version"],
                "non_empty_event_fields": invented,
            },
        )
    )

    require(
        lead.put(path + "/event", json={"expected_version": 0, "event": EVENT}),
        200,
        "event",
    )
    require(
        lead.put(path + "/skills/me", json={"expected_version": 0, "data": SKILLS}),
        200,
        "lead skills",
    )

    for session, name, role in ((member, "member", "member"), (mentor, "mentor", "mentor")):
        invite = require(
            lead.post(path + "/invitations", json={"role": role}), 201, "invite " + name
        ).json()
        pending = require(
            session.post(API + "/invitations/accept", json={"token": invite["token"]}),
            200,
            "accept " + name,
        ).json()
        require(
            lead.patch(path + "/members/" + pending["id"], json={"action": "approve"}),
            200,
            "approve " + name,
        )
        if role == "member":
            require(
                session.put(path + "/skills/me", json={"expected_version": 0, "data": SKILLS}),
                200,
                "member skills",
            )

    members = require(lead.get(path + "/members"), 200, "members").json()
    owner = next(m["id"] for m in members if m["role"] == "teamlead")
    reviewer = next(m["id"] for m in members if m["role"] == "member")
    member_view = require(member.get(path + "/plan"), 200, "member plan read").json()
    lead_snapshot = require(lead.get(path + "/snapshot"), 200, "lead snapshot").json()
    member_snapshot = require(member.get(path + "/snapshot"), 200, "member snapshot").json()
    checks.append(
        expect(
            "two_sessions_and_acl",
            member_view["approved"] is None
            and member_snapshot["work"] == lead_snapshot["work"]
            and outsider.get(path + "/members").status_code == 404
            and outsider.get(path + "/plan").status_code == 404,
            {
                "member_plan": member_view["approved"],
                "same_work": member_snapshot["work"] == lead_snapshot["work"],
                "outsider": outsider.get(path + "/plan").status_code,
            },
        )
    )

    case = require(
        lead.post(path + "/case/manual", json={"expected_version": 0, "text": CASE_TEXT}),
        201,
        "case",
    ).json()
    require(
        lead.put(
            path + "/requirements/draft",
            json={
                "case_version_id": case["id"],
                "expected_version": 0,
                "items": [item(case)],
                "reason": "",
            },
        ),
        200,
        "requirements draft",
    )
    published = require(
        lead.post(
            path + "/requirements/approve",
            headers={"Idempotency-Key": "req-approve"},
            json={
                "case_version_id": case["id"],
                "expected_version": 1,
                "reason": "Confirmed against the case",
            },
        ),
        200,
        "requirements approve",
    ).json()
    req = published["items"][0]["id"]

    lobby = require(lead.get(path + "/lobby"), 200, "lobby").json()
    confirmation = require(
        lead.post(
            path + "/lobby/confirm-team",
            json={"expected_version": lobby["lobby_version"], "reason": "Roster checked"},
        ),
        200,
        "lobby confirm",
    ).json()
    checks.append(
        expect(
            "lobby_confirmed",
            lobby["missing_event_fields"] == []
            and confirmation["confirmation_status"] == "confirmed"
            and confirmation["ready_for_roles"] is True,
            {
                "lobby_version": confirmation["lobby_version"],
                "missing_event_fields": lobby["missing_event_fields"],
            },
        )
    )

    roles = require(
        lead.put(
            path + "/working-roles/draft",
            json={
                "expected_version": 0,
                "phase": "preliminary",
                "assignments": [assignment(m, req) for m in members if m["role"] != "mentor"],
            },
        ),
        200,
        "roles draft",
    ).json()
    roles_approved = require(
        lead.post(
            path + "/working-roles/approve",
            headers={"Idempotency-Key": "roles-approve"},
            json={"reason": "Roster checked", "expected_version": roles["version"]},
        ),
        200,
        "roles approve",
    ).json()

    concepts = require(
        lead.put(
            path + "/concepts",
            json={
                "expected_version": 0,
                "concepts": [option(req, "Planner"), option(req, "Notebook")],
            },
        ),
        200,
        "concepts",
    ).json()
    chosen, declined = concepts["data"]["concepts"]
    selected = require(
        lead.post(
            path + "/concepts/" + chosen["id"] + "/select",
            headers={"Idempotency-Key": "concept-select"},
            json={"reason": "Human selection", "expected_version": concepts["version"]},
        ),
        200,
        "concept select",
    )
    checks.append(
        expect(
            "concept_human_selection",
            selected.json()["data"]["declined_ids"] == [declined["id"]],
            selected.json()["data"]["declined_ids"],
        )
    )

    reconfirmed = require(
        lead.post(
            path + "/working-roles/reconfirm",
            headers={"Idempotency-Key": "roles-reconfirm"},
            json={
                "reason": "Refine after concept selection",
                "expected_version": roles_approved["version"],
            },
        ),
        200,
        "roles reconfirm",
    ).json()
    checks.append(
        expect(
            "roles_refined_after_concept",
            reconfirmed["version"] > roles_approved["version"],
            {"before": roles_approved["version"], "after": reconfirmed["version"]},
        )
    )

    passport_draft = require(
        lead.put(
            path + "/passport/draft",
            json={
                "expected_version": 0,
                "delivery_format": "Repository and demo",
                "success_criteria": [{"requirement_id": req, "check": "Verify published README"}],
                "excluded_features": ["Notifications"],
                "evidence_limits": ["Prototype only"],
            },
        ),
        200,
        "passport draft",
    )
    passport = require(
        lead.post(
            path + "/passport/approve",
            headers={"Idempotency-Key": "passport-approve"},
            json={
                "reason": "Passport checked",
                "expected_version": passport_draft.json()["version"],
            },
        ),
        200,
        "passport approve",
    ).json()

    invalid = plan_content(owner, reviewer, req)
    invalid["tasks"][0]["depends_on"] = ["B"]
    draft_invalid = require(
        lead.put(
            path + "/plan/draft",
            json={
                "passport_id": passport["id"],
                "plan": invalid,
                "expected_version": 0,
                "reason": "Cycle attempt",
            },
        ),
        200,
        "plan draft cycle",
    ).json()
    cycle_codes = {issue["code"] for issue in draft_invalid["validation"]["errors"]}
    rejected = lead.post(
        path + "/plan/approve",
        headers={"Idempotency-Key": "plan-approve-cycle"},
        json={"expected_version": draft_invalid["version"], "reason": "Should fail"},
    )
    checks.append(
        expect(
            "cycle_rejected",
            "dependency_cycle" in cycle_codes
            and rejected.status_code in {409, 422}
            and error_code(rejected) == "plan_invalid",
            {
                "codes": sorted(cycle_codes),
                "status": rejected.status_code,
                "code": error_code(rejected),
            },
        )
    )

    valid = plan_content(owner, reviewer, req)
    draft_plan = require(
        lead.put(
            path + "/plan/draft",
            json={
                "passport_id": passport["id"],
                "plan": valid,
                "expected_version": draft_invalid["version"],
                "reason": "Valid plan",
            },
        ),
        200,
        "plan draft",
    ).json()
    approved = require(
        lead.post(
            path + "/plan/approve",
            headers={"Idempotency-Key": "plan-approve"},
            json={"expected_version": draft_plan["version"], "reason": "Human approval"},
        ),
        200,
        "plan approve",
    ).json()
    state = require(lead.get(path + "/plan"), 200, "plan state").json()
    checks.append(
        expect(
            "plan_approved_and_readable",
            approved["state"] == "approved"
            and state["approved"]["id"] == approved["id"]
            and state["task_count"] == 2,
            {"approved": approved["id"], "tasks": state["task_count"]},
        )
    )

    baseline = require(lead.get(path + "/snapshot"), 200, "baseline snapshot").json()

    root_task, child_task = state["tasks"]
    criterion = root_task["criteria"][0]["id"]
    task_url = path + "/plan/tasks/" + root_task["id"]
    started = require(
        lead.post(
            task_url + "/transitions",
            headers={"Idempotency-Key": "task-start"},
            json={"expected_version": 1, "action": "start", "reason": "Starting work"},
        ),
        200,
        "task start",
    ).json()
    blocked_child = lead.get(path + "/plan/tasks/" + child_task["id"]).json()
    checks.append(
        expect(
            "dependency_blocks_child",
            started["status"] == "in_progress"
            and blocked_child["actions"]["start"]["allowed"] is False,
            {
                "root": started["status"],
                "child_start": blocked_child["actions"]["start"]["allowed"],
            },
        )
    )

    result = require(
        lead.post(
            task_url + "/results",
            headers={"Idempotency-Key": "result-create"},
            json={
                "expected_version": started["version"],
                "summary": "Completed the work and recorded the test",
                "claimed_criterion_ids": [criterion],
            },
        ),
        201,
        "result create",
    ).json()
    result_url = path + "/results/" + result["id"]
    evidence = require(
        lead.post(
            result_url + "/evidence",
            headers={"Idempotency-Key": "evidence-create"},
            json={
                "expected_version": result["task_version"],
                "criterion_id": criterion,
                "kind": "check_log",
                "text": "Observed expected output on a local run",
            },
        ),
        201,
        "evidence create",
    ).json()
    external = require(
        lead.post(
            result_url + "/evidence",
            headers={"Idempotency-Key": "evidence-external"},
            json={
                "expected_version": evidence["task_version"],
                "criterion_id": criterion,
                "kind": "check_log",
                "source": "external_ai",
                "text": "External assistant report, verified manually before use",
            },
        ),
        201,
        "external ai evidence",
    ).json()
    submitted = require(
        lead.post(
            task_url + "/transitions",
            headers={"Idempotency-Key": "submit-review"},
            json={
                "expected_version": external["task_version"],
                "action": "submit_for_review",
                "reason": "Ready for review",
                "result_id": result["id"],
                "result_version": 1,
            },
        ),
        200,
        "submit for review",
    ).json()
    checks.append(
        expect(
            "report_does_not_complete",
            submitted["status"] == "review",
            submitted["status"],
        )
    )

    verdict = require(
        member.post(
            result_url + "/reviews",
            headers={"Idempotency-Key": "review-verdict"},
            json={
                "expected_version": submitted["version"],
                "criterion_id": criterion,
                "decision": "confirmed",
                "verification_kind": "documented_check",
                "method": "Manual run",
                "reason": "Reproduced locally",
                "evidence_ids": [evidence["id"]],
                "limitations": ["Local environment"],
            },
        ),
        201,
        "review verdict",
    ).json()

    ai_state = require(
        lead.get(result_url + "/critical-review"), 200, "critical review state"
    ).json()
    checks.append(
        expect(
            "critical_review_reports_unavailable",
            ai_state["state"] == "unavailable",
            ai_state,
        )
    )

    completed = require(
        member.post(
            task_url + "/transitions",
            headers={"Idempotency-Key": "task-complete"},
            json={
                "expected_version": verdict["task_version"],
                "action": "complete",
                "reason": "Review confirmed",
                "result_id": result["id"],
                "result_version": 1,
                "critical_review": {
                    "manual_reason": "Hako disabled in the smoke environment",
                    "limitations": ["Local environment only"],
                },
            },
        ),
        200,
        "complete with manual critical review",
    ).json()
    child_after = lead.get(path + "/plan/tasks/" + child_task["id"]).json()
    checks.append(
        expect(
            "manual_critical_review_and_unblock",
            completed["status"] == "done"
            and completed["result"]["confirmation_current"] is True
            and child_after["actions"]["start"]["allowed"] is True,
            {
                "status": completed["status"],
                "confirmation_current": completed["result"]["confirmation_current"],
                "child_start": child_after["actions"]["start"]["allowed"],
            },
        )
    )

    snapshot = require(lead.get(path + "/snapshot"), 200, "snapshot").json()
    work = require(lead.get(path + "/work-state"), 200, "work-state").json()
    feed = require(
        lead.get(path + "/events", params={"after": baseline["cursor"]}), 200, "events"
    ).json()
    checks.append(
        expect(
            "snapshot_matches_work_state",
            work == snapshot["work"] and snapshot["work"]["kanban"]["cards"],
            {"cards": len(snapshot["work"]["kanban"]["cards"])},
        )
    )
    checks.append(
        expect(
            "events_cursor_contract",
            feed["reason"] is None
            and feed["cursor"] != baseline["cursor"]
            and feed["events"]
            and any(event["kind"].startswith("task_") for event in feed["events"]),
            {
                "events": [event["kind"] for event in feed["events"]],
                "reason": feed["reason"],
            },
        )
    )

    spaces = {
        entry["kind"]: entry["id"]
        for entry in require(member.get(path + "/threads"), 200, "threads").json()
    }
    team = path + "/threads/" + spaces["team"] + "/messages"
    private = path + "/threads/" + spaces["private"] + "/messages"
    require(
        member.post(
            team,
            headers={"Idempotency-Key": "team-message"},
            json={"body": "Synthetic team message"},
        ),
        201,
        "team message",
    )
    require(
        member.post(
            private,
            headers={"Idempotency-Key": "private-message"},
            json={"body": "Synthetic private message"},
        ),
        201,
        "private message",
    )
    team_history = require(lead.get(team), 200, "team history").json()
    jobs = member.get(path + "/jobs").json()
    no_fake_answer = not any(job["operation"] == "chat_answer" for job in jobs) and not any(
        job["state"] == "succeeded" for job in jobs
    )
    checks.append(
        expect(
            "threads_and_privacy",
            [row["body"] for row in team_history["messages"]] == ["Synthetic team message"]
            and lead.get(private).status_code == 404
            and mentor.get(path + "/threads").status_code == 403
            and no_fake_answer,
            {
                "team_messages": len(team_history["messages"]),
                "lead_private": lead.get(private).status_code,
                "mentor_threads": mentor.get(path + "/threads").status_code,
                "jobs": [(job["operation"], job["state"], job["error_code"]) for job in jobs],
            },
        )
    )

    memory = require(member.get(path + "/memory"), 200, "memory list").json()
    checks.append(
        expect(
            "memory_acl_and_manual_mode",
            memory == [] and mentor.get(path + "/memory").status_code == 403,
            {"memory": memory, "mentor": mentor.get(path + "/memory").status_code},
        )
    )

    idea = {
        "problem": "Teams lose decisions",
        "target_audience": "Novice hackathon teams",
        "ideal_result": "Every decision is visible",
        "selected_idea": "A shared decision log",
        "value": "Less repeated work",
    }
    first_artifact = require(
        lead.put(path + "/artifacts/idea", json={"data": idea, "expected_version": 0}),
        200,
        "idea artifact create",
    ).json()
    stale_artifact = lead.put(path + "/artifacts/idea", json={"data": idea, "expected_version": 0})
    second_artifact = require(
        lead.put(
            path + "/artifacts/idea",
            json={"data": idea | {"value": "One visible source of truth"}, "expected_version": 1},
        ),
        200,
        "idea artifact update",
    ).json()
    read_artifact = require(lead.get(path + "/artifacts/idea"), 200, "idea artifact read")
    checks.append(
        expect(
            "artifact_version_conflict",
            first_artifact["version"] == 1
            and second_artifact["version"] == 2
            and stale_artifact.status_code == 409
            and error_code(stale_artifact) == "version_conflict"
            and read_artifact.json()["data"]["value"] == "One visible source of truth",
            {
                "versions": [first_artifact["version"], second_artifact["version"]],
                "stale_status": stale_artifact.status_code,
                "stale_code": error_code(stale_artifact),
            },
        )
    )

    own_skills = require(member.get(path + "/skills/me"), 200, "own skills").json()
    team_skills = require(lead.get(path + "/skills"), 200, "team skills").json()
    checks.append(
        expect(
            "skills_scope",
            own_skills["version"] >= 1
            and {row["membership_id"] for row in team_skills} == {owner, reviewer}
            and all("private_constraints" not in row["data"] for row in team_skills)
            and mentor.get(path + "/skills").status_code == 403,
            {
                "own_version": own_skills["version"],
                "team_members": sorted(row["membership_id"] for row in team_skills),
                "mentor_team_skills": mentor.get(path + "/skills").status_code,
            },
        )
    )

    tech_baseline = require(lead.get(path + "/snapshot"), 200, "technical baseline").json()
    producer = technical_publish(
        lead,
        path,
        "tech-producer",
        technical_resource(
            "component",
            "Producer",
            owner_id=owner,
            technologies=["Python"],
            responsibilities=["Serve the API"],
        ),
    )
    consumer = technical_publish(
        lead,
        path,
        "tech-consumer",
        technical_resource(
            "component",
            "Consumer",
            owner_id=reviewer,
            technologies=["React"],
            responsibilities=["Read the API"],
        ),
    )
    workspace = technical_publish(
        lead,
        path,
        "tech-workspace",
        technical_resource(
            "workspace",
            "Shared workspace",
            integration_owner_id=reviewer,
            components=[producer["resource_id"], consumer["resource_id"]],
            stack=["FastAPI", "React"],
        ),
    )
    contract_data = technical_resource(
        "contract",
        "Exchange contract",
        interface_type="http",
        owner_id=owner,
        providers=[producer["resource_id"]],
        consumers=[consumer["resource_id"]],
        task_ids=[root_task["id"]],
        http={"method": "GET", "path": "/value", "response": "JSON integer"},
    )
    contract = technical_publish(lead, path, "tech-contract", contract_data)
    artifact = technical_publish(
        lead,
        path,
        "tech-artifact",
        technical_resource(
            "artifact",
            "Prototype",
            resource_type="prototype",
            version_label="1",
            component_id=producer["resource_id"],
            commit_hash="a" * 40,
        ),
    )
    overview = require(lead.get(path + "/technical-workspace"), 200, "technical overview").json()
    contract_state = require(
        lead.get(path + "/technical-workspace/resources/" + contract["resource_id"]),
        200,
        "technical contract state",
    ).json()
    approved_contract = contract_state["approved"]
    changed_contract = technical_publish(
        lead,
        path,
        "tech-contract-v2",
        contract_data
        | {
            "breaking": True,
            "compatibility_notes": "The consumer must read a string",
            "adaptation": "Update the consumer parser",
            "http": {"method": "GET", "path": "/value", "response": "JSON string"},
        },
        resource=approved_contract["resource_id"],
        version=approved_contract["version"],
    )
    impact = require(
        lead.get(path + "/technical-workspace/revisions/" + changed_contract["id"] + "/impact"),
        200,
        "technical impact",
    ).json()
    lead_tech = require(lead.get(path + "/technical-workspace"), 200, "lead technical view").json()
    member_tech = require(
        member.get(path + "/technical-workspace"), 200, "member technical view"
    ).json()
    tech_feed = require(
        lead.get(path + "/events", params={"after": tech_baseline["cursor"]}),
        200,
        "technical events",
    ).json()
    tech_events = [
        event["kind"] for event in tech_feed["events"] if event["kind"].startswith("technical_")
    ]
    kinds = {row["kind"] for row in overview["resources"]}
    checks.append(
        expect(
            "technical_workspace_and_resync",
            overview["workspace"] is not None
            and workspace["state"] == "approved"
            and artifact["state"] == "approved"
            and {"component", "contract", "artifact"} <= kinds
            and changed_contract["version"] > approved_contract["version"]
            and str(root_task["id"]) in {str(value) for value in impact["task_ids"]}
            and lead_tech["context_fingerprint"] == member_tech["context_fingerprint"]
            and bool(tech_events),
            {
                "kinds": sorted(kinds),
                "contract_version": [approved_contract["version"], changed_contract["version"]],
                "impact_tasks": impact["task_ids"],
                "same_fingerprint": lead_tech["context_fingerprint"]
                == member_tech["context_fingerprint"],
                "events": tech_events,
            },
        )
    )

    require(lead.post(API + "/auth/logout"), 204, "logout")
    checks.append(
        expect(
            "logout_invalidates_session",
            lead.get(API + "/auth/me").status_code == 401,
            lead.get(API + "/auth/me").status_code,
        )
    )


def main() -> int:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    base = ROOT / "qa/BASE_AND_HEAD.txt"
    product_base = next(
        line.split(":", 1)[1].strip()
        for line in base.read_text(encoding="utf-8").splitlines()
        if line.startswith(("PRODUCT_BASE:", "BASE_SHA:", "HEAD:"))
    )
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    checks: list[dict] = []
    failure: str | None = None

    with tempfile.TemporaryDirectory(prefix="hako-smoke-") as tmp:
        log_path = Path(tmp) / "server.log"
        env = os.environ | {
            "DATABASE_PATH": str(Path(tmp) / "smoke.sqlite3"),
            "AUTH_SECURE_COOKIE": "false",
            "AI_DISABLED": "true",
            "HAKO_ENABLED": "false",
            "CORS_ORIGINS": "http://127.0.0.1:5173",
        }
        command = [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ]
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
            )
            try:
                wait_for_health(url, process, log_path)
                run_flow(url, checks)
            except Exception as exc:  # noqa: BLE001 - evidence must record any failure
                failure = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
        tail = log_path.read_text(encoding="utf-8")[-4000:]

    result = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "harness_commit": commit,
        "product_base": product_base,
        "base_url": url,
        "server_command": " ".join(command),
        "environment": {
            "AUTH_SECURE_COOKIE": "false",
            "AI_DISABLED": "true",
            "HAKO_ENABLED": "false",
            "database": "temporary SQLite, deleted after the run",
        },
        "status": "PASS" if failure is None else "FAIL",
        "checks": checks,
        "failure": failure,
        "not_run": [
            "real GigaChat provider and answer quality (real calls forbidden)",
            "browser E2E (frontend has no auth UI and no CSRF header)",
            "team size boundaries 2/6/20/50/51 and concurrent operations",
            "backup/restore, retention and tombstone policy",
        ],
        "server_log_tail": tail,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for check in checks:
        print(f"PASS  {check['name']}")
    if failure:
        print(f"FAIL  {failure}")
    print(f"{len(checks)} checks, status={result['status']}, evidence={OUT.relative_to(ROOT)}")
    return 0 if failure is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
