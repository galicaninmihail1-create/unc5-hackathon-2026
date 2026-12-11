"""Scoped questions, distinct training audiences and a human submission snapshot."""

from datetime import UTC, datetime, timedelta

from test_auth import browser, register
from test_execution import materialize
from test_governance import command, offer
from test_lobby import joined
from test_memberships import create
from test_planning import create_app
from test_verification import require


def test_team_mentor_question_grant_and_revocation(settings):
    app = create_app(settings)
    with (
        browser(app) as lead,
        browser(app) as caller,
        browser(app) as mentor,
        browser(app) as other,
    ):
        for i, browser_ in enumerate((lead, caller, mentor, other)):
            register(browser_, f"persona{i}")
        path = create(lead)
        joined(lead, caller, path)
        joined(lead, other, path)
        mentor_id = joined(lead, mentor, path, "mentor")["id"]
        governance = path + "/governance"
        questions = path + "/mentor/questions"
        assert mentor.get(path + "/mentor/summary").status_code == 404
        assert mentor.get(path + "/defense").status_code == 404
        grant = offer(
            lead,
            governance,
            "team-mentor",
            "delegate",
            {
                "recipient_id": mentor_id,
                "scope": "team_mentor",
                "reason": "Project questions",
                "expires_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
            },
        )
        assert grant["status"] == "accepted"
        delegation = f"{governance}/delegations/{grant['result_ref']}"
        require(command(mentor, delegation + "/accept", "accept", expected_version=1), 200)
        assert require(mentor.get(path + "/mentor/summary"), 200)["scope"] == "team"

        submitted = require(
            command(caller, questions, "question", text="How to verify the demo?"), 201
        )
        address = questions + "/" + submitted["question_id"]
        assert other.get(address).status_code == 404
        assert require(other.get(questions), 200) == []
        assert require(mentor.get(address), 200)["allowed_actions"] == ["reply"]
        answer = {"expected_version": 1, "text": "Use the documented local check."}
        answered = require(command(mentor, address + "/reply", "reply", **answer), 200)
        assert answered["status"] == "answered"
        assert require(command(mentor, address + "/reply", "reply", **answer), 200) == answered
        assert require(caller.get(address), 200)["answer"] == answer["text"]
        require(command(lead, delegation + "/revoke", "revoke", expected_version=2), 200)
        assert mentor.get(address).status_code == 404
        assert mentor.get(path + "/mentor/summary").status_code == 404
        assert mentor.get(path + "/defense").status_code == 404


def test_defense_practice_has_an_explicit_audience_and_submission_preserves_claims(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        register(teammate, "teammate")
        path, _, _ = materialize(lead, member=teammate)
        base = path + "/defense"
        before = require(lead.get(base), 200)
        assert before["confirmed_readiness"] == "unconfirmed"
        assert before["submission"] is None
        assert before["results"] == []
        shared = {"expected_basis": before["basis"], "explicit_consent": True}
        private = require(
            command(lead, base + "/practice", "private", scope="private", **shared), 201
        )
        team = require(command(lead, base + "/practice", "team", scope="team", **shared), 201)
        assert teammate.get(base + "/practice/" + private["session_id"]).status_code == 404
        assert require(teammate.get(base + "/practice/" + team["session_id"]), 200) == team

        receipt = offer(
            lead,
            path + "/governance",
            "submit",
            "submit_project",
            {
                "expected_plan_id": before["plan_id"],
                "expected_requirements_revision_id": before["requirements_revision_id"],
                "expected_basis": before["basis"],
                "claimed_readiness": "partial",
                "notes": "Remaining checks are explicitly recorded.",
            },
        )
        assert receipt["status"] == "accepted"
        after = require(teammate.get(base), 200)
        assert after["submission"]["submission_id"] == receipt["result_ref"]
        assert after["submission"]["claimed_readiness"] == "partial"
        assert after["submission"]["confirmed_readiness"] == "unconfirmed"
        assert all(
            task["status"] != "done" for task in require(lead.get(path + "/plan"), 200)["tasks"]
        )
