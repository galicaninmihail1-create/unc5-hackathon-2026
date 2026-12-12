import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from test_auth import browser, register
from test_cases import draft, item, publish
from test_hako import enabled as hako_enabled
from test_hako import first_job, review, run
from test_launch import (
    LaunchFake,
    decide,
    initialize,
    make_passport,
    preliminary,
    select,
    start_launch,
)
from test_lobby import EVENT, INTERVAL, save_skills
from test_project_integrity import plan as sprint

from backend.ai.case_analysis import AnalysisReply
from backend.api.auth import COOKIE
from backend.api.lobby_models import EventDetails
from backend.api.plan_models import PlanContent
from backend.database import store
from backend.database.cases import CASE_SCHEMA
from backend.database.hako import HAKO_SCHEMA
from backend.database.identity import IDENTITY_SCHEMA
from backend.database.launch import LAUNCH_SCHEMA, migrate_hako
from backend.database.lobby import LOBBY_SCHEMA
from backend.database.membership import MEMBERSHIP_SCHEMA
from backend.database.store import SCHEMA, Database
from backend.main import create_app as make_app
from backend.services import planning
from backend.services.hako_worker import Worker
from backend.services.plan_validation import graph_report, validate_plan

BEGIN = datetime(2026, 12, 10, 7, tzinfo=UTC)


def before_event():
    return BEGIN - timedelta(minutes=5)


def create_app(settings, *, clock=before_event):
    return make_app(settings, planning_clock=clock)


def enabled(settings):
    app, config = hako_enabled(settings)
    app.state.hako_jobs.planning_clock = before_event
    app.state.planning.clock = before_event
    return app, config


def minute(offset):
    return (BEGIN + timedelta(minutes=offset)).isoformat()


def window(start, end):
    return {"start": minute(start), "end": minute(end)}


def task(key, member, req, start=0, end=30, **overrides):
    return {
        "local_id": key,
        "title": f"Work {key}",
        "description": "Publish checkable material",
        "goal": "Meet the stated requirement",
        "direction": "Backend",
        "phase": "development",
        "stage": "Delivery",
        "assignee_membership_id": member,
        "estimate_minutes": end - start,
        "work_intervals": [window(start, end)],
        "deadline": minute(end),
        "expected_result": f"Artifact {key}",
        "acceptance_criteria": ["Material can be read"],
        "requirement_ids": [req],
        "verification_method": "Open the saved artifact",
        "confirmation_policy": "criteria",
    } | overrides


def content(member, req):
    return {
        "tasks": [
            task("A", member, req),
            task("B", member, req, 30, 50, depends_on=["A"], milestone_id="demo"),
        ],
        "reservations": [
            {
                "kind": kind,
                "membership_id": member,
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


def setup(lead, member=None, mentor=None, member_availability=None):
    path, case, req, members = initialize(
        lead, member=member, mentor=mentor, member_availability=member_availability
    )
    pre = preliminary(lead, path, req, [m for m in members if m["role"] != "mentor"])
    select(lead, path, req)
    decide(lead, path, "/working-roles/reconfirm", pre["version"], "refine").raise_for_status()
    make_passport(lead, path, req).raise_for_status()
    passport = decide(lead, path, "/passport/approve", 1, "passport").json()
    owner = next(m["id"] for m in members if m["role"] == "teamlead")
    return path, case, req, owner, passport["id"]


def save(client, path, passport, plan, expected=0, reason="Manual plan"):
    return client.put(
        path + "/plan/draft",
        json={
            "passport_id": passport,
            "plan": plan,
            "expected_version": expected,
            "reason": reason,
        },
    )


def approve(client, path, expected=1, key="approval", **changes):
    return client.post(
        path + "/plan/approve",
        headers={"Idempotency-Key": key},
        json={
            "expected_version": expected,
            "reason": "Human decision",
        }
        | changes,
    )


def validation(data, people, req):
    return validate_plan(
        PlanContent.model_validate(data),
        people,
        {req: {"mandatory": True}},
        EventDetails.model_validate(EVENT),
    )


def codes(report):
    return {entry["code"] for entry in report["errors"]}


def graph(data):
    return graph_report(PlanContent.model_validate({"tasks": data}).tasks)


def test_cpm_parallel_paths_and_float():
    owner, req = str(uuid4()), str(uuid4())
    tasks = [
        task("A", owner, req, estimate_minutes=20),
        task("B", owner, req, estimate_minutes=20),
        task("C", owner, req, estimate_minutes=30, depends_on=["A", "B"]),
        task("D", owner, req, estimate_minutes=15),
        task("E", owner, req, estimate_minutes=8, depends_on=["D"]),
    ]
    report, errors = graph(tasks)
    assert not errors
    assert report["duration_minutes"] == 50
    assert report["critical_task_ids"] == ["A", "B", "C"]
    assert report["critical_edges"] == [{"from": "A", "to": "C"}, {"from": "B", "to": "C"}]
    assert report["timing"]["D"] == {
        "early_start": 0,
        "early_finish": 15,
        "late_start": 27,
        "late_finish": 42,
        "float_minutes": 27,
    }
    assert report["timing"]["E"]["late_finish"] == 50
    order = report["topological_order"]
    assert order.index("A") < order.index("C") and order.index("D") < order.index("E")
    assert graph([])[0]["duration_minutes"] == 0
    assert graph([])[0]["status"] == "empty"
    tasks[0]["estimate_minutes"] = None
    missing, errors = graph(tasks)
    assert not errors and missing["status"] == "missing_estimates"
    assert missing["duration_minutes"] is None and not missing["critical_task_ids"]


@pytest.mark.parametrize(
    ("deps", "code", "cycle"),
    [
        ([["A"], [], []], "self_dependency", set()),
        ([["B"], ["A"], []], "dependency_cycle", {"A", "B"}),
        ([["B"], ["C"], ["A"]], "dependency_cycle", {"A", "B", "C"}),
        ([[], ["A", "A"], []], "duplicate_dependency", set()),
        ([[], ["missing"], []], "unknown_dependency", set()),
        ([[], [str(uuid4())], []], "unknown_dependency", set()),
    ],
)
def test_bad_graph(deps, code, cycle):
    owner, req = str(uuid4()), str(uuid4())
    report, errors = graph(
        [
            task(key, owner, req, depends_on=parents)
            for key, parents in zip("ABC", deps, strict=True)
        ]
    )
    assert report["status"] == "invalid_graph" and report["duration_minutes"] is None
    issue = next(e for e in errors if e["code"] == code)
    assert set(issue.get("task_ids", [])) == cycle


def test_resource_conflicts_even_with_a_short_cpm():
    owner, req = str(uuid4()), str(uuid4())
    data = content(owner, req)
    data["tasks"][1].update(
        work_intervals=[window(10, 30)], deadline=minute(29), estimate_minutes=50
    )
    report = validation(data, {owner: {"availability": [window(0, 60)]}}, req)
    assert report["graph"]["duration_minutes"] == 80
    assert not report["schedule_feasible"]
    assert {
        "overlapping_work",
        "outside_availability",
        "dependency_order_violation",
        "deadline_missed",
        "capacity_exceeded",
        "insufficient_scheduled_minutes",
    } <= codes(report)
    load = report["workload"][0]
    assert load["estimated_minutes"] == 80 and load["reserved_minutes"] == 50
    assert load["available_minutes"] == 60 and load["overload_minutes"] == 70


def test_split_windows_distinguish_unknown_empty_and_time_gaps():
    owner, req = str(uuid4()), str(uuid4())
    data = content(owner, req)
    data["tasks"][0]["work_intervals"] = [window(0, 10), window(20, 40)]
    data["tasks"][0]["deadline"] = minute(40)
    data["tasks"][1]["work_intervals"] = [window(40, 60)]
    data["tasks"][1]["deadline"] = minute(60)
    data["milestones"][0]["due_at"] = minute(60)
    report = validation(data, {owner: {"availability": [window(0, 10), window(20, 110)]}}, req)
    assert report["schedule_feasible"] and report["status"] == "valid", report["errors"]
    assert report["workload"][0]["remaining_minutes"] == 0
    data["tasks"][0]["work_intervals"] = [window(0, 40)]
    assert "outside_availability" in codes(
        validation(data, {owner: {"availability": [window(0, 10), window(20, 110)]}}, req)
    )
    unknown = validation(data, {owner: {}}, req)
    assert unknown["workload"][0]["available_minutes"] is None
    assert "availability_unknown" in codes(unknown)
    empty = validation(data, {owner: {"availability": []}}, req)
    assert empty["workload"][0]["available_minutes"] == 0
    assert "outside_availability" in codes(empty) and "availability_unknown" not in codes(empty)


def test_outside_event_and_optional_coverage():
    owner, req = str(uuid4()), str(uuid4())
    data = content(owner, req)
    data["tasks"] = [
        task("A", owner, req, 1430, 1490, required=False, optional_reason="Only if there is time")
    ]
    data["milestones"] = []
    report = validation(data, {owner: {"availability": [window(0, 1500)]}}, req)
    assert {"deadline_outside_event", "interval_outside_event", "mandatory_uncovered"} <= codes(
        report
    )
    assert report["coverage"][0]["optional_task_ids"] == ["A"]


def test_manual_approve_tasks_guards_idempotency_history_restart(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as external:
        register(lead, "lead")
        register(member, "member")
        register(external, "external")
        path, _, req, owner, passport = setup(lead, member=member)
        legacy = lead.post(path + "/tasks", json={"title": "Old issue", "status": "done"}).json()
        plan = content(owner, req)
        reply = save(lead, path, passport, plan)
        assert reply.status_code == 200, reply.text
        first = reply.json()
        plan["tasks"][0]["title"] = "Build the demo"
        second = save(lead, path, passport, plan, expected=1).json()
        assert second["version"] == 2
        comparison = lead.get(
            path + "/plan/versions/" + second["id"], params={"compare_to": first["id"]}
        ).json()["comparison"]
        assert comparison["tasks"]["changed"] == {"A": ["title"]}
        assert save(lead, path, passport, plan, expected=1).status_code == 409
        assert save(member, path, passport, plan, expected=2).status_code == 403
        assert external.get(path + "/plan").status_code == 404
        assert external.get(path + "/plan/versions/" + first["id"]).status_code == 404

        validated = lead.post(path + "/plan/validate", json={"expected_version": 2}).json()
        assert validated == second["validation"] and validated["status"] == "valid", validated
        assert validated["coverage"][0]["status"] == "planned"
        assert lead.get(path + "/plan/workload").json()["schedule_feasible"]
        assert lead.get(path + "/plan/graph").json()["graph"]["duration_minutes"] == 50
        assert approve(member, path, 2).status_code == 403
        response = approve(lead, path, 2)
        assert response.status_code == 200, response.text
        approved = response.json()
        assert approved["draft_id"] == second["id"]
        assert approve(lead, path, 2).json() == approved
        assert approve(lead, path, 2, key="different").json() == approved
        assert (
            approve(lead, path, 2, reason="different").json()["error"]["code"]
            == "idempotency_conflict"
        )
        assert approve(lead, path).status_code == 409
        assert save(lead, path, passport, plan, expected=3).status_code == 409
        assert len(lead.get(path + "/plan/versions").json()) == 3
        state = member.get(path + "/plan").json()
        assert state["task_count"] == 2 and state["ready_for_execution"]
        a, b = state["tasks"]
        assert a["status"] == "todo" and b["status"] == "blocked"
        assert b["execution"]["work_status"] == "todo"
        assert b["depends_on"] == [a["id"]]
        assert state["milestones"][0]["task_ids"] == [b["id"]]
        assert member.get(path + "/tasks/me").json() == []
        assert [x["id"] for x in lead.get(path + "/tasks/me").json()] == [a["id"], b["id"]]
        assert lead.get(path + "/tasks").json() == [legacy]
        assert lead.get(path + "/progress").json()["total"] == 1
        stem = path + "/tasks/" + a["id"]
        for response in (
            lead.patch(stem, json={"status": "done", "assignee": "Name"}),
            lead.put(
                stem + "/assignment", json={"expected_version": 1, "assignee_membership_id": None}
            ),
            lead.delete(stem),
            lead.post(path + "/sprints", json=sprint(a["id"])),
        ):
            assert response.status_code == 409, response.text
            assert response.json()["error"]["code"] == "plan_task_protected"
        assert (
            member.post(
                path + f"/plan/tasks/{a['id']}/start", json={"expected_version": 1}
            ).status_code
            == 403
        )
        block = lead.post(path + f"/plan/tasks/{b['id']}/start", json={"expected_version": 1})
        assert block.json()["error"]["code"] == "unmet_dependencies"
        started = lead.post(path + f"/plan/tasks/{a['id']}/start", json={"expected_version": 1})
        assert started.status_code == 200, started.text
        assert started.json()["version"] == 2 and started.json()["status"] == "in_progress"
        assert (
            lead.post(
                path + f"/plan/tasks/{a['id']}/start", json={"expected_version": 1}
            ).status_code
            == 409
        )
        cookie = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as reopened:
        current = reopened.get(path + "/plan").json()
        assert current["tasks"][0]["status"] == "in_progress"
        assert [x["kind"] for x in current["tasks"][0]["history"]] == ["created", "started"]
        assert current["approved"] == approved
        assert reopened.delete(path).status_code == 204


def test_invalid_coverage_duplicates_milestones_and_fictitious_ai_fields(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, req, owner, passport = setup(lead)
        data = content(owner, req)
        data["tasks"][0]["requirement_ids"] = [str(uuid4())]
        data["tasks"][1].update(requirement_ids=[], required=False)
        data["tasks"][1]["depends_on"] = ["B"]
        data["tasks"].append(deepcopy(data["tasks"][0]) | {"local_id": "duplicate"})
        data["reservations"].pop()
        draft_result = save(lead, path, passport, data).json()
        assert {
            "unknown_requirement",
            "mandatory_uncovered",
            "optional_reason_missing",
            "milestone_requirement_without_task",
            "self_dependency",
            "duplicate_task_work",
            "reservation_missing",
        } <= codes(draft_result["validation"])
        assert approve(lead, path).json()["error"]["code"] == "plan_invalid"
        data["tasks"][0]["verification_method"] = " "
        assert save(lead, path, passport, data, 1).status_code == 422
        assert (
            save(lead, path, passport, content(owner, req) | {"duration_minutes": 1}, 1).status_code
            == 422
        )
        assert not lead.get(path + "/plan").json()["tasks"]


def test_explicit_risk_acceptance_and_review_policy(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, req, owner, passport = setup(lead)
        data = content(owner, req)
        data["tasks"][0] |= {"priority": "critical", "confirmation_policy": "self"}
        invalid = save(lead, path, passport, data).json()
        assert "critical_evidence_required" in codes(invalid["validation"])
        data["tasks"][0] |= {
            "confirmation_policy": "evidence",
            "review_limitation": "No second participant",
        }
        revised = save(lead, path, passport, data, 1).json()
        assert revised["validation"]["status"] == "valid"
        assert approve(lead, path, 2).json()["error"]["code"] == "plan_risk_reason_required"
        accepted = approve(
            lead, path, 2, accepted_risk_reason="Check the published artifact"
        ).json()
        assert accepted["risk_reason"] == "Check the published artifact"


def test_draft_becomes_stale_after_availability_change(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, req, owner, passport = setup(lead)
        data = content(owner, req)
        save(lead, path, passport, data).raise_for_status()
        save_skills(
            lead, path, 1, availability=[window(0, 100)], private_constraints="Changed privately"
        ).raise_for_status()
        stale = lead.get(path + "/plan").json()
        assert stale["needs_review"] and stale["validation_status"] == "stale"
        assert approve(lead, path).json()["error"]["code"] == "plan_stale"
        assert stale["draft"]["data"]["tasks"] and not stale["ready_for_execution"]


def test_approved_plan_survives_new_requirements(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, case, req, owner, passport = setup(lead)
        save(lead, path, passport, content(owner, req)).raise_for_status()
        result = approve(lead, path).json()
        original = lead.get(path + "/plan").json()
        draft(lead, path, case, [item(case, id=req)], version=1, reason="Review").raise_for_status()
        publish(lead, path, case, version=2, key="new-req").raise_for_status()
        current = lead.get(path + "/plan").json()
        assert current["approved"] == result
        assert current["needs_review"] and not current["ready_for_execution"]
        assert current["tasks"] == original["tasks"]
        assert approve(lead, path, key="replay-with-new-key").json() == result


def test_inactive_mentor_and_foreign_membership_rejected(settings):
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as mentor:
        register(lead, "lead")
        register(mentor, "mentor")
        path, _, req, owner, passport = setup(lead, mentor=mentor)
        assert mentor.get(path + "/plan").status_code == 200
        assert mentor.get(path + "/tasks/me").status_code == 403
        # A mentor does not participate in the capacity model.
        mentor_id = next(
            m["id"] for m in lead.get(path + "/members").json() if m["role"] == "mentor"
        )
        data = content(owner, req)
        data["tasks"][0]["assignee_membership_id"] = mentor_id
        data["tasks"][1]["assignee_membership_id"] = str(uuid4())
        response = save(lead, path, passport, data)
        assert response.status_code == 200, response.text
        invalid = response.json()["validation"]
        assert {e["task_id"] for e in invalid["errors"] if e["code"] == "invalid_assignee"} == {
            "A",
            "B",
        }
        assert approve(lead, path).status_code == 409


def test_member_can_start_own_task_but_loses_access_on_removal(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, _, req, owner, passport = setup(lead, member=member, member_availability=[INTERVAL])
        other = next(m["id"] for m in lead.get(path + "/members").json() if m["role"] == "member")
        data = content(owner, req)
        data["tasks"][0]["assignee_membership_id"] = other
        save(lead, path, passport, data).raise_for_status()
        approve(lead, path).raise_for_status()
        a, b = member.get(path + "/plan").json()["tasks"]
        assert [x["id"] for x in member.get(path + "/tasks/me").json()] == [a["id"]]
        start = path + f"/plan/tasks/{a['id']}/start"
        assert member.post(start, json={"expected_version": 1}).json()["status"] == "in_progress"
        assert (
            member.post(
                path + f"/plan/tasks/{b['id']}/start", json={"expected_version": 1}
            ).status_code
            == 403
        )
        assert lead.delete(path + "/members/" + other).status_code == 204
        assert member.get(path + "/tasks/me").status_code == 404
        assert member.post(start, json={"expected_version": 2}).status_code == 404
        stale = lead.get(path + "/plan").json()
        assert stale["needs_review"] and stale["tasks"][0]["needs_assignment"]
        assert stale["tasks"][0]["status"] == "blocked"
        assert stale["tasks"][0]["execution"]["work_status"] == "in_progress"


def test_mid_approval_rollback_and_concurrent_retry(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, req, owner, passport = setup(lead)
        save(lead, path, passport, content(owner, req)).raise_for_status()

        def broken(conn, project, actor, task_id, member_id, expected):
            planning_assign(conn, project, actor, task_id, member_id, expected)
            raise sqlite3.IntegrityError("synthetic write failure")

        planning_assign = planning.assign
        with monkeypatch.context() as patch:
            patch.setattr(planning, "assign", broken)
            assert approve(lead, path).status_code == 409
        for table in (
            "tasks",
            "plan_tasks",
            "task_assignments",
            "plan_milestones",
            "task_dependencies",
            "plan_approval_requests",
        ):
            with Database(settings.database_path).transaction() as repo:
                assert repo.connection.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        assert not lead.get(path + "/plan").json()["approved"]
        cookie = lead.cookies[COOKIE]
        barrier = Barrier(2)

        def compete(key):
            with browser(app, cookies={COOKIE: cookie}) as concurrent:
                barrier.wait(timeout=5)
                response = approve(concurrent, path, key=key)
                assert response.status_code == 200, response.text
                return response.json()

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(compete, ["approval", "second-key"]))
        assert outcomes[0] == outcomes[1]
        assert lead.get(path + "/plan").json()["task_count"] == 2


def test_hako_plan_repair_context_draft_and_human_approval(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, owner, passport = setup(lead)
        good = content(owner, req)
        save(lead, path, passport, good).raise_for_status()
        bad = deepcopy(good)
        bad["tasks"][1]["depends_on"] = ["B"]
        fake = LaunchFake(bad, good)
        response = start_launch(lead, path, case, "/plan/generate")
        assert response.status_code == 202, response.text
        assert (
            start_launch(lead, path, case, "/plan/generate").json()["id"] == response.json()["id"]
        )
        assert run(Worker.for_local_provider(app.state.hako_jobs, fake))
        plan_job = first_job(lead, path)
        assert plan_job["state"] == "succeeded", plan_job
        assert [v[2] for v in fake.calls] == [None, "self_dependency"]
        context = fake.calls[0][1]["untrusted_project"]
        assert context["passport"]["concept"]
        assert context["participants"][owner]["availability"]
        public_context = json.dumps(context)
        assert all(
            term not in public_context
            for term in (
                "PRIVATE",
                "LEAD ONLY",
                "private_constraints",
                "planning_constraints",
                "skill_revisions",
                "authority_revision",
                "instruction_version",
                "prompt_versions",
                "project_name",
                "team_name",
            )
        )
        proposal = plan_job["proposal_id"]
        suggestion = lead.get(path + f"/proposals/{proposal}").json()
        assert suggestion["result"]["validation"]["graph"]["duration_minutes"] == 50
        endpoint = path + f"/proposals/{proposal}/accept"
        refused = lead.post(
            endpoint, headers={"Idempotency-Key": "replace"}, json={"expected_version": 1}
        )
        assert refused.json()["error"]["code"] == "replace_draft_required"
        accept = lead.post(
            endpoint,
            headers={"Idempotency-Key": "replace"},
            json={"expected_version": 1, "replace_draft": True},
        )
        assert accept.status_code == 200, accept.text
        snapshot = lead.get(path + "/plan").json()
        assert snapshot["draft"]["id"] == accept.json()["applied_plan_id"]
        assert snapshot["draft"]["source"] == "hako"
        assert not snapshot["approved"] and not snapshot["tasks"]
        assert approve(lead, path, 2).status_code == 200


@pytest.mark.parametrize("change", ["cancel", "draft", "availability"])
def test_worker_discards_outdated_result(settings, change):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, owner, passport = setup(lead)
        data = content(owner, req)
        job = start_launch(lead, path, case, "/plan/generate").json()
        entered, release = Event(), Event()

        class Paused:
            async def analyze_launch(self, operation, context, repair):
                entered.set()
                if not await asyncio.to_thread(release.wait, 6):
                    raise RuntimeError("test did not release worker")
                return AnalysisReply(json.dumps(data))

        with ThreadPoolExecutor(1) as pool:
            done = pool.submit(run, Worker.for_local_provider(app.state.hako_jobs, Paused()))
            try:
                assert entered.wait(5)
                if change == "cancel":
                    lead.post(path + f"/jobs/{job['id']}/cancel").raise_for_status()
                elif change == "draft":
                    save(lead, path, passport, data).raise_for_status()
                else:
                    save_skills(
                        lead, path, 1, availability=[INTERVAL | {"end": minute(110)}]
                    ).raise_for_status()
            finally:
                release.set()
            assert done.result()
        updated = lead.get(path + f"/jobs/{job['id']}").json()
        assert updated["state"] == ("canceled" if change == "cancel" else "stale")
        assert not updated["proposal_id"]


def test_invalid_hako_stops_after_one_repair(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, owner, passport = setup(lead)
        start_launch(lead, path, case, "/plan/generate").raise_for_status()
        invalid = content(owner, req) | {"computed_score": 100}
        fake = LaunchFake(invalid, invalid)
        assert run(Worker.for_local_provider(app.state.hako_jobs, fake))
        assert len(fake.calls) == 2
        failed = first_job(lead, path)
        assert failed["error_code"] == "ai_response_invalid"
        proposal = lead.get(path + "/proposals/" + failed["proposal_id"]).json()
        assert review(lead, path, proposal).status_code == 409
        assert save(lead, path, passport, content(owner, req)).status_code == 200


def test_v9_migrates_v8_queue_and_legacy_tasks_with_rollback(settings, monkeypatch):
    db = Database(settings.database_path)
    with closing(db.connect()) as conn, conn:
        for ddl in (
            *SCHEMA,
            *IDENTITY_SCHEMA,
            *MEMBERSHIP_SCHEMA,
            *LOBBY_SCHEMA,
            *CASE_SCHEMA,
            *HAKO_SCHEMA,
            *LAUNCH_SCHEMA,
        ):
            conn.execute(ddl)
        migrate_hako(conn)
        conn.execute("INSERT INTO projects VALUES ('p', '{}')")
        conn.execute("INSERT INTO users VALUES ('u','user','User','mock')")
        conn.execute("INSERT INTO tasks VALUES ('t','p',NULL,NULL,'{\"sprint_id\":null}')")
        conn.execute("""INSERT INTO case_versions VALUES
            ('c','p',1,'u','2026-12-10T00:00:00Z','manual',NULL,'hash',X'00','{}')""")
        conn.execute("""INSERT INTO requirement_revisions
            VALUES ('r','p','c',1,'approved','u','2026-12-10T00:00:00Z','','[]',NULL)""")
        conn.execute("""INSERT INTO launch_versions VALUES
            ('l','p','roles',1,'draft','refined','c','r','u','2026-12-10T00:00:00Z','','{}','{}')""")
        conn.execute("""INSERT INTO ai_jobs(id,project_id,actor_id,case_version_id,operation,state,
            input,fingerprint,max_attempts,created_at,next_attempt_at)
            VALUES ('j','p','u','c','role_refinement','succeeded','{}','fp',1,0,0)""")
        conn.execute("INSERT INTO ai_job_requests VALUES ('p','k','c',0,'j')")
        conn.execute("""INSERT INTO ai_proposals(id,project_id,job_id,validation_status,notices,
            provenance,created_at,applied_launch_id)
            VALUES ('x','p','j','valid','[]','{}',0,'l')""")
        conn.execute("""INSERT INTO ai_usage(
            id,job_id,attempt_token,purpose,reserved_at,total_tokens)
            VALUES ('usage','j','lease','generate',0,42)""")
        conn.execute("PRAGMA user_version=8")
    migrate = store.migrate_planning_jobs

    def broken(conn):
        migrate(conn)
        conn.execute("INVALID DDL")

    with monkeypatch.context() as patch:
        patch.setattr(store, "migrate_planning_jobs", broken)
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (8,)
        assert conn.execute("SELECT id FROM ai_jobs").fetchone() == ("j",)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='plan_versions'").fetchone()
            is None
        )
    db.initialize()
    db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (28,)
        assert conn.execute("SELECT operation FROM ai_jobs").fetchone() == ("role_refinement",)
        assert conn.execute("SELECT job_id,total_tokens FROM ai_usage").fetchone() == ("j", 42)
        assert conn.execute(
            "SELECT applied_launch_id,applied_plan_id FROM ai_proposals"
        ).fetchone() == ("l", None)
        assert conn.execute("SELECT job_id FROM ai_job_requests").fetchone() == ("j",)
        assert conn.execute("SELECT data FROM tasks").fetchone() == ('{"sprint_id":null}',)
        assert conn.execute("SELECT count(*) FROM plan_versions").fetchone() == (0,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
