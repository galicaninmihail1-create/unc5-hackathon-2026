"""One project through the existing HTTP workflow and offline Hako jobs."""

from test_auth import browser, register
from test_cases import draft, publish, upload
from test_hako import TEXT, Fake, first_job, review, run
from test_launch import decide, make_passport, preliminary, select
from test_lobby import INTERVAL, confirm, joined, save_event, save_skills, snapshot
from test_memberships import create
from test_planning import approve, content, enabled, save
from test_results import move, verdict, write
from test_verification import CriticalFake, critical_plan, prepare, require

from backend.services.hako_worker import Worker


def test_project_from_registration_to_human_verified_result(settings):
    app, _ = enabled(settings)
    with browser(app) as lead, browser(app) as reviewer:
        register(lead, "lead")
        reviewer_user = register(reviewer, "reviewer").json()
        path = create(lead)
        require(save_event(lead, path, expected_participants=2), 200)
        joined(lead, reviewer, path)
        require(save_skills(lead, path), 200)
        require(save_skills(reviewer, path, availability=[INTERVAL]), 200)

        case = require(upload(lead, path, "case.txt", TEXT.encode()), 201)
        assert run(Worker.for_local_provider(app.state.hako_jobs, Fake()))
        analysis = first_job(lead, path)
        assert analysis["state"] == "succeeded"
        proposal = require(lead.get(path + "/proposals/" + analysis["proposal_id"]), 200)
        assert require(lead.get(path + "/requirements"), 200)["approved"] is None
        require(review(lead, path, proposal), 200)
        extracted = require(lead.get(path + "/requirements"), 200)["draft"]["items"][0]
        confirmed = {key: value for key, value in extracted.items() if key != "author_id"}
        require(
            draft(
                lead,
                path,
                case,
                [confirmed | {"review_status": "confirmed"}],
                1,
                "Verified against source",
            ),
            200,
        )
        req = require(publish(lead, path, case, 2), 200)["items"][0]["id"]
        require(confirm(lead, path, snapshot(lead, path)["lobby_version"], "Roster checked"), 200)

        members = require(lead.get(path + "/members"), 200)
        owner = next(member["id"] for member in members if member["role"] == "teamlead")
        roles = preliminary(lead, path, req, members)
        select(lead, path, req)
        require(decide(lead, path, "/working-roles/reconfirm", roles["version"], "reconfirm"), 200)
        require(make_passport(lead, path, req), 200)
        passport = require(decide(lead, path, "/passport/approve", 1, "passport"), 200)
        plan = content(owner, req)
        critical_plan(lead, reviewer_user["id"])(path, req, owner, plan)
        require(save(lead, path, passport["id"], plan), 200)
        require(approve(lead, path), 200)
        task = require(lead.get(path + "/plan"), 200)["tasks"][0]
        url, result, criterion, material = prepare(lead, path, task)

        critical = result + "/critical-review"
        require(write(lead, critical, "review", expected_version=5), 202)
        assert run(Worker.for_local_provider(app.state.hako_jobs, CriticalFake()))
        state = require(lead.get(critical), 200)
        assert state["state"] == "completed"
        resolution = {
            "proposal_id": state["proposal_id"],
            "limitations": ["Reviewed synthetic material"],
            "addressed_findings": {criterion: "Checked the saved log"},
        }
        assert (
            move(reviewer, url, "complete", 5, result, critical_review=resolution).status_code
            == 409
        )
        require(
            verdict(
                reviewer,
                result,
                5,
                criterion,
                evidence=[material],
                verification_kind="documented_check",
            ),
            201,
        )
        final = require(move(reviewer, url, "complete", 6, result, critical_review=resolution), 200)
        assert final["status"] == "done"
        assert final["result"]["confirmation_current"]
