"""Regressions for the BE-006B-R findings, with a controlled planning clock."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from test_auth import browser, register
from test_cases import draft, item, manual, publish
from test_hako import first_job, review, run
from test_launch import LaunchFake, decide, initialize, option, preliminary, start_launch
from test_lobby import EVENT, joined, save_event, save_skills
from test_planning import (
    BEGIN,
    approve,
    codes,
    content,
    create_app,
    enabled,
    minute,
    save,
    setup,
    task,
    window,
)

from backend.api.lobby_models import EventDetails
from backend.api.plan_models import PlanContent
from backend.database.store import Database
from backend.services.hako_worker import Worker
from backend.services.plan_validation import validate_plan


def gap(req, revision):
    return {
        "requirement_id": req,
        "requirement_revision_id": revision,
        "reason": "The allotted time permits one artifact.",
        "consequence": "The second deliverable is outside the proposed submission.",
        "recovery_action": "Request clarification and reserve a follow-up slot.",
    }


def two_requirements(lead, member=None):
    path, case, req, members = initialize(lead, member=member)
    added = item(case, description="Second output")
    draft(lead, path, case, [item(case, id=req), added], 1, "Second output").raise_for_status()
    response = publish(lead, path, case, 2, key="two-requirements")
    response.raise_for_status()
    revision = response.json()
    omitted = revision["items"][1]["id"]
    pre = preliminary(lead, path, req, members)
    owner = next(m["id"] for m in members if m["role"] == "teamlead")
    return path, case, req, omitted, revision["id"], pre, owner


def passport(lead, path, req, extra, pre, selection):
    confirmed = decide(lead, path, "/working-roles/reconfirm", pre["version"], "refine")
    confirmed.raise_for_status()
    result = lead.put(
        path + "/passport/draft",
        json={
            "expected_version": 0,
            "delivery_format": "Repository and demo",
            "success_criteria": [
                {"requirement_id": ref, "check": "Open the saved artifact"} for ref in (req, extra)
            ],
        },
    )
    result.raise_for_status()
    version = decide(lead, path, "/passport/approve", result.json()["version"], "passport")
    version.raise_for_status()
    assert version.json()["basis"]["selection_id"] == selection["id"]
    return version.json()


def select_partial(lead, path, req, omitted, revision):
    result = lead.put(
        path + "/concepts",
        json={
            "expected_version": 0,
            "concepts": [option(req, coverage_gaps=[gap(omitted, revision)])],
        },
    )
    result.raise_for_status()
    draft_result = result.json()
    concept = draft_result["data"]["concepts"][0]
    endpoint = path + "/concepts/" + concept["id"] + "/select"
    body = {"expected_version": draft_result["version"], "reason": "A first artifact is achievable"}
    denied = lead.post(endpoint, headers={"Idempotency-Key": "select"}, json=body)
    assert denied.json()["error"]["code"] == "coverage_acceptance_mismatch"
    approved = lead.post(
        endpoint,
        headers={"Idempotency-Key": "select"},
        json=body | {"accepted_gap_ids": [omitted]},
    )
    approved.raise_for_status()
    result = approved.json()
    assert result["data"]["partial"]
    assert result["data"]["coverage_gaps"][0]["acceptance"]["draft_id"] == draft_result["id"]
    return result


def test_partial_concept_passport_plan_start_and_history(settings):
    app = create_app(settings)
    with browser(app) as lead:
        user = register(lead, "lead").json()
        path, _, req, omitted, revision, pre, owner = two_requirements(lead)
        selection = select_partial(lead, path, req, omitted, revision)
        approved_passport = passport(lead, path, req, omitted, pre, selection)
        data = approved_passport["data"]
        assert data["partial"]
        assert next(row for row in data["requirements"] if row["id"] == omitted)["mandatory"]
        assert {criterion["requirement_id"] for criterion in data["success_criteria"]} == {
            req,
            omitted,
        }
        assert data["concept_coverage_gaps"][0]["acceptance_status"] == "accepted"

        plan = content(owner, req)
        id_ = approved_passport["id"]
        incomplete = save(lead, path, id_, plan).json()
        assert "mandatory_uncovered" in codes(incomplete["validation"])
        assert approve(lead, path).json()["error"]["code"] == "plan_invalid"
        plan["coverage_gaps"] = [gap(omitted, revision)]
        result = save(lead, path, id_, plan, 1)
        result.raise_for_status()
        report = result.json()["validation"]
        assert report["partial"] and report["schedule_feasible"]
        assert report["coverage_gaps"][0]["acceptance_status"] == "pending"
        assert approve(lead, path, 2).json()["error"]["code"] == "coverage_acceptance_mismatch"
        assert approve(lead, path, 2, accepted_gap_ids=[omitted, omitted]).status_code == 422
        assert approve(lead, path, 2, accepted_gap_ids=[req]).status_code == 422
        accepted = approve(lead, path, 2, accepted_gap_ids=[omitted])
        accepted.raise_for_status()
        historical = accepted.json()
        acceptance = historical["validation"]["coverage_gaps"][0]["acceptance"]
        assert acceptance["actor_id"] == user["id"]
        assert acceptance["draft_id"] == result.json()["id"] and acceptance["draft_version"] == 2
        coverage = next(
            row for row in historical["validation"]["coverage"] if row["requirement_id"] == omitted
        )
        assert coverage["mandatory"] and coverage["status"] == "unplanned"
        assert coverage["verification_status"] == "unverified"
        assert approve(lead, path, 2, accepted_gap_ids=[omitted]).json() == historical
        progress = lead.get(path + "/work-state").json()["progress"]["mandatory_requirements"]
        assert (progress["numerator"], progress["denominator"]) == (0, 2)
        assert progress["state_counts"]["unplanned"] == 1
        state = lead.get(path + "/plan").json()
        card = state["tasks"][0]
        started = lead.post(path + f"/plan/tasks/{card['id']}/start", json={"expected_version": 1})
        started.raise_for_status()
        app.state.planning.clock = lambda: BEGIN + timedelta(days=10)
        assert lead.get(path + "/plan").json()["approved"] == historical


@pytest.mark.parametrize(
    "kind,issue",
    [
        ("foreign", "invalid_coverage_gap"),
        ("duplicate", "duplicate_coverage_gap"),
        ("stale", "stale_coverage_gap"),
    ],
)
def test_gap_ids_and_versions_cannot_be_forged(settings, kind, issue):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, req, omitted, revision, pre, owner = two_requirements(lead)
        other, _, foreign, _ = initialize(lead, "Foreign")
        assert other != path
        proposals = [gap(omitted, revision)]
        if kind == "foreign":
            proposals[0]["requirement_id"] = foreign
        elif kind == "duplicate":
            proposals *= 2
        else:
            proposals[0]["requirement_revision_id"] = str(uuid4())
        response = lead.put(
            path + "/concepts",
            json={
                "expected_version": 0,
                "concepts": [option(req, coverage_gaps=proposals)],
            },
        )
        assert response.status_code == 422 and response.json()["error"]["code"] == issue
        selection = select_partial(lead, path, req, omitted, revision)
        id_ = passport(lead, path, req, omitted, pre, selection)["id"]
        invalid = save(lead, path, id_, content(owner, req) | {"coverage_gaps": proposals}).json()
        assert issue in codes(invalid["validation"])
        assert approve(lead, path, accepted_gap_ids=[omitted]).status_code == 409
        forbidden = gap(omitted, revision) | {"mandatory": False}
        assert (
            save(
                lead, path, id_, content(owner, req) | {"coverage_gaps": [forbidden]}, 1
            ).status_code
            == 422
        )


def test_empty_plan_and_missing_estimate_have_different_outcomes(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, req, owner, id_ = setup(lead)
        result = save(lead, path, id_, {"tasks": []}).json()["validation"]
        assert "empty_plan" in codes(result)
        assert approve(lead, path, accepted_risk_reason="Accept everything").status_code == 409
        plan = content(owner, req)
        plan["tasks"][1]["estimate_minutes"] = None
        check = save(lead, path, id_, plan, 1).json()["validation"]
        assert check["status"] == "valid" and check["schedule_status"] == "uncertain"
        assert check["graph"]["duration_minutes"] is None
        assert check["calendar"]["timing"]["B"]["latest_start_at"] is None
        assert check["calendar"]["timing"]["A"]["unresolved_successor_ids"] == ["B"]
        assert approve(lead, path, 2).json()["error"]["code"] == "plan_risk_reason_required"
        approve(lead, path, 2, accepted_risk_reason="Estimate will be revisited").raise_for_status()
        assert lead.get(path + "/plan").json()["tasks"][1]["estimate_minutes"] is None


def test_clock_between_validation_and_approval(settings):
    clock = [BEGIN - timedelta(minutes=5)]
    app = create_app(settings, clock=lambda: clock[0])
    with browser(app) as lead:
        register(lead, "lead")
        path, _, req, owner, id_ = setup(lead)
        saved = save(lead, path, id_, content(owner, req)).json()
        valid = lead.post(path + "/plan/validate", json={"expected_version": 1}).json()
        assert valid["schedule_feasible"] and valid == saved["validation"]
        clock[0] = BEGIN + timedelta(minutes=1)
        assert approve(lead, path, accepted_risk_reason="Even if late").status_code == 409
        late = lead.post(path + "/plan/validate", json={"expected_version": 1}).json()
        assert "interval_in_past" in codes(late)
        assert late["workload"][0]["remaining_available_minutes"] == 119
        clock[0] = BEGIN + timedelta(days=2)
        past = lead.post(path + "/plan/validate", json={"expected_version": 1}).json()
        assert past["workload"][0]["remaining_available_minutes"] == 0
        assert "backward_deadline_conflict" in codes(past)
        assert approve(lead, path).status_code == 409
        snapshot = lead.get(path + "/plan").json()
        assert snapshot["draft"] == saved and snapshot["approved"] is None


def calendar_report(owner, req, data, **windows):
    return validate_plan(
        PlanContent.model_validate(data),
        {owner: {"availability": windows.pop("availability", [window(0, 120)])}},
        {req: {"mandatory": True}},
        EventDetails.model_validate(EVENT | windows),
        as_of=BEGIN,
    )


def test_known_absolute_backward_graph_and_separate_wait():
    owner, req = str(uuid4()), str(uuid4())
    data = content(owner, req)
    data["tasks"][0].update(deadline=minute(60))
    data["tasks"][1].update(
        deadline=minute(55),
        planned_start=minute(30),
        planned_end=minute(55),
        autonomous_wait_minutes=5,
    )
    result = calendar_report(owner, req, data)
    assert result["schedule_feasible"], result["errors"]
    timing = result["calendar"]["timing"]
    assert timing["B"]["latest_finish_at"] == minute(55).replace("+00:00", "Z")
    assert timing["B"]["latest_start_at"] == minute(30).replace("+00:00", "Z")
    assert timing["A"]["latest_start_at"] == minute(0).replace("+00:00", "Z")
    assert {bound["kind"] for bound in timing["B"]["bounds"]} == {
        "horizon",
        "task_deadline",
        "milestone",
    }
    assert timing["A"]["bounds"][-1]["kind"] == "dependent_task"
    assert result["graph"]["duration_minutes"] == result["workload"][0]["estimated_minutes"] == 50


@pytest.mark.parametrize("defense, expected", [(120, 110), (100, 100), (110, 110), (None, None)])
def test_dual_horizon_uses_earliest_deadline(owner_and_req, defense, expected):
    owner, req = owner_and_req
    data = content(owner, req)
    data["tasks"][0].update(horizon="both")
    check = calendar_report(
        owner,
        req,
        data,
        submission_deadline=minute(110),
        defense_at=minute(defense) if defense else None,
    )
    oriented = check["calendar"]["timing"]["A"]
    assert oriented["horizon_deadline"] == (
        minute(expected).replace("+00:00", "Z") if expected else None
    )
    if not defense:
        assert "horizon_unavailable" in codes(check)


@pytest.fixture
def owner_and_req():
    return str(uuid4()), str(uuid4())


def test_defense_work_after_submission_depends_on_event_rules(owner_and_req):
    owner, req = owner_and_req
    data = content(owner, req)
    data["tasks"].append(
        task(
            "Defense",
            owner,
            req,
            110,
            125,
            depends_on=["B"],
            phase="defense",
            horizon="defense",
        )
    )
    data["reservations"][3].update(window=window(125, 130), horizon="defense")
    windows = {
        "submission_deadline": minute(110),
        "defense_at": minute(140),
        "availability": [window(0, 140)],
    }
    allowed = calendar_report(owner, req, data, **windows, post_submission_preparation="allowed")
    assert allowed["schedule_feasible"], allowed["errors"]
    unknown = calendar_report(owner, req, data, **windows)
    assert {warning["code"] for warning in unknown["warnings"]} == {"post_submission_rules_unknown"}
    forbidden = calendar_report(
        owner, req, data, **windows, post_submission_preparation="forbidden"
    )
    assert "post_submission_work_forbidden" in codes(forbidden)
    data["tasks"][-1]["horizon"] = "both"
    assert "deadline_outside_event" in codes(calendar_report(owner, req, data, **windows))


def test_short_and_long_events_are_not_continuous_capacity(owner_and_req):
    owner, req = owner_and_req
    data = content(owner, req)
    short = calendar_report(owner, req, data, submission_deadline=minute(5), defense_at=None)
    assert {
        "critical_path_exceeds_event",
        "capacity_exceeded",
        "backward_deadline_conflict",
    } <= codes(short)
    assert short["workload"][0]["remaining_available_minutes"] == 5
    later = 1007 * 60
    data["tasks"][1].update(work_intervals=[window(later, later + 20)], deadline=minute(later + 20))
    data["milestones"][0]["due_at"] = minute(later + 30)
    long = calendar_report(
        owner,
        req,
        data,
        submission_deadline=minute(1008 * 60),
        defense_at=None,
        availability=[window(0, 120), window(later, later + 60)],
    )
    assert long["schedule_feasible"] and long["graph"]["duration_minutes"] == 50
    assert long["workload"][0]["available_minutes"] == 180


def test_availability_history_and_incompatible_windows(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, _, _, _ = setup(lead)
        save_event(
            lead, path, 1, submission_deadline=minute(90), defense_at=minute(140)
        ).raise_for_status()
        save_skills(
            lead, path, 1, availability=[window(95, 140)], private_constraints="Secret profile fact"
        ).raise_for_status()
        save_event(
            lead, path, 2, submission_deadline=minute(90), defense_at=minute(130)
        ).raise_for_status()
        profile = lead.get(path + "/skills/me").json()
        assert profile["incompatible_availability_indices"] == [0] and not profile["complete"]
        assert lead.get(path + "/skills").json()[0]["incompatible_availability_indices"] == [0]
        with Database(settings.database_path).transaction() as repo:
            row = repo.connection.execute(
                "SELECT details FROM membership_events "
                "WHERE kind='event_window_changed' ORDER BY rowid DESC"
            ).fetchone()
            assert "Secret profile fact" not in row[0]
            assert (
                json.loads(row[0])["submitted_availability"][0]["profile_version"]
                == profile["version"]
            )


def test_candidate_then_published_change_has_local_and_transitive_impact(settings):
    with browser(create_app(settings)) as lead, browser(create_app(settings)) as unrelated:
        register(lead, "lead")
        register(unrelated, "late")
        path, case, req, second, revision, pre, owner = two_requirements(lead)
        selection = select_partial(lead, path, req, second, revision)
        id_ = passport(lead, path, req, second, pre, selection)["id"]
        plan = content(owner, req)
        plan["tasks"][1].update(requirement_ids=[second], milestone_id=None)
        plan["tasks"].append(task("C", owner, req, 50, 60, depends_on=["B"]))
        plan["milestones"] = []
        save(lead, path, id_, plan).raise_for_status()
        approved = approve(lead, path).json()
        candidate = manual(lead, path, version=1)
        state = lead.get(path + "/plan").json()
        assert state["candidate_case_version_id"] == candidate["id"]
        assert state["effective_case_version_id"] == case["id"]
        assert not state["needs_review"]
        draft(
            lead,
            path,
            candidate,
            [item(candidate, id=req), item(candidate, id=second, description="Revised second")],
            2,
            "Second changed only",
        ).raise_for_status()
        publish(lead, path, candidate, 3, key="candidate-published").raise_for_status()
        state = lead.get(path + "/plan").json()
        a, b, c = state["tasks"]
        assert state["needs_review"] and state["approved"] == approved
        workspace = lead.get(path + "/work-state").json()
        assert workspace["basis"]["plan_needs_review"]
        assert (
            next(row for row in workspace["chapters"] if row["id"] == "planning")["state"]
            == "needs_review"
        )
        board = {card["id"]: card for card in workspace["kanban"]["cards"]}
        assert board[a["id"]]["status"] == "todo"
        assert all(board[card["id"]]["status"] == "blocked" for card in (b, c))
        assert board[c["id"]]["version"] == 1
        assert a["impact"]["status"] == "unaffected"
        assert b["impact"]["reasons"] == [
            {"code": "requirement_changed", "requirement_ids": [second]}
        ]
        assert c["impact"]["reasons"] == [
            {"code": "dependency_needs_review", "dependency_id": b["id"]}
        ]
        blocked = lead.post(path + f"/plan/tasks/{b['id']}/start", json={"expected_version": 1})
        assert blocked.json()["error"]["code"] == "plan_task_needs_review"
        lead.post(
            path + f"/plan/tasks/{a['id']}/start", json={"expected_version": 1}
        ).raise_for_status()
        joined(lead, unrelated, path)
        assert unrelated.get(path + "/plan").json()["tasks"][0]["status"] == "in_progress"


def test_rechecks_approval_after_transfer_before_transaction(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        old = register(lead, "lead").json()
        new = register(member, "member").json()
        path, _, req, owner, id_ = setup(lead, member=member)
        save(lead, path, id_, content(owner, req)).raise_for_status()
        recipient = next(
            m["id"] for m in lead.get(path + "/members").json() if m["user_id"] == new["id"]
        )
        original = app.state.auth.project_role

        def transfer_after_check(user, project):
            role = original(user, project)
            if user == old["id"] and role == "teamlead":
                app.state.memberships.transfer(project, user, recipient)
            return role

        monkeypatch.setattr(app.state.auth, "project_role", transfer_after_check)
        assert approve(lead, path).status_code == 403
        assert not member.get(path + "/plan").json()["tasks"]


def test_hako_can_propose_gap_but_never_accepts_and_old_proposal_stales(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, omitted, revision, pre, owner = two_requirements(lead)
        selection = select_partial(lead, path, req, omitted, revision)
        id_ = passport(lead, path, req, omitted, pre, selection)["id"]
        start_launch(lead, path, case, "/plan/generate").raise_for_status()
        good = content(owner, req) | {"coverage_gaps": [gap(omitted, revision)]}
        spoof = content(owner, req) | {
            "coverage_gaps": [gap(omitted, revision) | {"acceptance_status": "accepted"}]
        }
        fake = LaunchFake(spoof, good)
        assert run(Worker.for_local_provider(app.state.hako_jobs, fake))
        assert [call[2] for call in fake.calls] == [None, "invalid_schema"]
        job = first_job(lead, path)
        proposal = lead.get(path + f"/proposals/{job['proposal_id']}").json()
        assert (
            proposal["result"]["validation"]["coverage_gaps"][0]["acceptance_status"] == "pending"
        )
        with Database(settings.database_path).transaction(write=True) as repo:
            repo.connection.execute(
                "UPDATE ai_jobs SET input=json_set(input,'$.schema_version','plan-1') WHERE id=?",
                (job["id"],),
            )
        assert review(lead, path, proposal).json()["error"]["code"] == "proposal_stale"
        save(lead, path, id_, good).raise_for_status()


def test_v9_snapshot_with_legacy_json_keeps_history_and_uuid(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, req, owner, id_ = setup(lead)
        save(lead, path, id_, content(owner, req)).raise_for_status()
        approved = approve(lead, path).json()
        current = lead.get(path + "/plan").json()
        task_ids = [card["id"] for card in current["tasks"]]
        db = Database(settings.database_path)
        with db.transaction(write=True) as repo:
            conn = repo.connection
            conn.execute(
                """UPDATE plan_versions SET validation=json_remove(validation,
                   '$.partial','$.coverage_gaps','$.schedule_status','$.calendar'),
                   data=json_remove(data,'$.coverage_gaps','$.demo_not_applicable_reason')
                   WHERE id=?""",
                (approved["id"],),
            )
        db.initialize()
        db.initialize()
        after = lead.get(path + "/plan").json()
        assert [card["id"] for card in after["tasks"]] == task_ids
        assert "partial" not in after["approved"]["validation"]
        assert "calendar" not in after["approved"]["validation"]
        assert approve(lead, path).json() == after["approved"]
        with db.transaction() as repo:
            assert repo.connection.execute("PRAGMA user_version").fetchone()[0] == 36
            assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_openapi_planning_schema_and_csrf(settings):
    with browser(create_app(settings)) as lead:
        schema = lead.get("/openapi.json").json()
        stem = "/api/v1/projects/{project_id}/plan"
        body = schema["paths"][stem]["get"]["responses"]["200"]["content"]["application/json"]
        assert body["schema"]["$ref"].endswith("/PlanSnapshot")
        approve_spec = schema["paths"][stem + "/approve"]["post"]
        csrf = next(p for p in approve_spec["parameters"] if p["name"] == "X-Hakai-CSRF")
        assert csrf["required"] and csrf["schema"]["const"] == "1"
        assert "403" in approve_spec["responses"] and "409" in approve_spec["responses"]
        assert "413" not in approve_spec["responses"]
