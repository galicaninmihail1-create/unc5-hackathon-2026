"""Standalone working projects do not require a fictitious event."""

from test_auth import browser, register
from test_cases import draft, item, manual, publish
from test_launch import decide, make_passport, preliminary, select
from test_lobby import save_skills, snapshot
from test_planning import approve, content, create_app, save
from test_verification import require


def test_personal_project_reaches_working_plan_without_event_or_task_deadline(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as anonymous:
        register(lead, "lead")
        url = "/api/v1/personal-projects"
        assert anonymous.post(url, json={"name": "Private work"}).status_code == 401
        project = require(lead.post(url, json={"name": "Private work"}), 201)
        path = "/api/v1/projects/" + project["id"]
        assert project["event"]["submission_deadline"] is None
        assert require(lead.get(path + "/governance"), 200)["project_kind"] == "own"
        require(save_skills(lead, path, availability=[]), 200)
        case = manual(lead, path)
        require(draft(lead, path, case, [item(case)]), 200)
        req = require(publish(lead, path, case), 200)["items"][0]["id"]
        lobby = snapshot(lead, path)
        assert lobby["missing_event_fields"] == []
        require(
            lead.post(
                path + "/lobby/confirm-team",
                json={
                    "expected_version": lobby["lobby_version"],
                    "reason": "Owner confirms working scope",
                },
            ),
            200,
        )
        roster = require(lead.get(path + "/members"), 200)
        preliminary_roles = preliminary(lead, path, req, roster)
        select(lead, path, req)
        require(decide(lead, path, "/working-roles/reconfirm", preliminary_roles["version"]), 200)
        require(make_passport(lead, path, req), 200)
        passport = require(decide(lead, path, "/passport/approve", 1, "passport"), 200)
        plan = content(roster[0]["id"], req)
        for task in plan["tasks"]:
            task.update(deadline=None, work_intervals=[], milestone_id=None)
        plan.update(reservations=[], milestones=[])
        require(save(lead, path, passport["id"], plan), 200)
        require(approve(lead, path), 200)
        approved = require(lead.get(path + "/plan"), 200)
        assert all(task.get("deadline") is None for task in approved["tasks"])
        assert approved["validation"]["calendar"]["submission_deadline"] is None
        assert require(lead.get(path + "/snapshot"), 200)["project_id"] == project["id"]
