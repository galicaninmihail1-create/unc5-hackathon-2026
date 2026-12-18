"""Shared work feedback and the evidence boundary of the project retrospective."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest
from test_auth import browser, register
from test_execution import add, materialize, resolve, route
from test_governance import command, offer
from test_hako_proactive import notices
from test_planning import create_app
from test_results import move, reviewer_plan, verdict
from test_verification import prepare, require
from test_work_support import instant, team

from backend.database import store


def grant_team(lead, mentor, path):
    ref = next(r["id"] for r in require(lead.get(path + "/members"), 200) if r["role"] == "mentor")
    decision = offer(
        lead,
        path + "/governance",
        "team-mentor",
        "delegate",
        {
            "recipient_id": ref,
            "scope": "team_mentor",
            "reason": "Shared work feedback",
            "expires_at": instant(),
        },
    )
    url = path + "/governance/delegations/" + decision["result_ref"]
    require(command(mentor, url + "/accept", "accept", expected_version=1), 200)
    return url


def add_note(person, path, task, key="note", status=201, **overrides):
    payload = (
        dict(
            kind="recommendation",
            subject="task",
            target=task["id"],
            expected_task_version=task["version"],
            text="Show a replayable demonstration.",
        )
        | overrides
    )
    return require(command(person, path + "/mentor/feedback", key, **payload), status)


def final(lead, path, **options):
    before = require(lead.get(path + "/defense/epilogue"), 200)
    payload = {
        "expected_basis": before["basis"],
        "defense": before["defense"],
        "notes": "Partial project",
    } | options
    return offer(lead, path + "/governance", "final", "finalize_project", payload)


def test_scoped_recommendation_is_shared_feedback_not_a_private_answer_or_review(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as mentor, browser(app) as other:
        register(lead, "lead")
        advisor = register(mentor, "advisor").json()["id"]
        register(other, "other")
        path, _, (root, child) = materialize(
            lead, mentor=mentor, member=other, change=reviewer_plan(lead, advisor)
        )
        notes = path + "/mentor/feedback"
        project = path.split("/")[-1]
        add_note(mentor, path, child, "denied", 404)
        add_note(lead, path, root, "not-mentor", 404)
        add_note(mentor, path, root, "version", 409, expected_task_version=3)
        question = require(
            command(
                other, path + "/mentor/questions", "q", task_id=root["id"], text="ROUTED_REQUEST"
            ),
            201,
        )
        answer = path + "/mentor/questions/" + question["question_id"] + "/reply"
        require(command(mentor, answer, "answer", expected_version=1, text="ROUTED_RESPONSE"), 200)
        first = add_note(mentor, path, root)
        assert first == add_note(mentor, path, root)
        assert first["source_current"] and first["source"]["task_version"] == 1
        add_note(mentor, path, root, "note", 409, text="Conflicting request")
        assert len(require(mentor.get(notes), 200)) == 1
        assert first["allowed_actions"] == []
        assert len(notices(lead, project, {"mentor_feedback"})) == 1
        assert not notices(other, project, {"mentor_feedback"})
        assert "replayable" not in str(notices(lead, project, {"mentor_feedback"}))
        assert require(lead.get(route(path, root)), 200)["version"] == 1
        marks = notes + "/" + first["feedback_id"] + "/marks"
        mark = {"expected_version": 1, "state": "needs_decision"}
        require(command(mentor, marks, "mark", **mark), 404)
        require(command(other, marks, "mark", **mark), 404)
        flagged = require(command(lead, marks, "mark", **mark), 200)
        assert flagged["version"] == 2 and flagged["state"] == "needs_decision"
        assert require(command(lead, marks, "mark", **mark), 200) == flagged
        require(command(lead, marks, "stale", expected_version=1, state="considered"), 409)
        epilogue = path + "/defense/epilogue"
        assert mentor.get(epilogue).status_code == 404
        before = require(other.get(epilogue), 200)
        assert "ROUTED_" not in str(before)
        facts = before["retrospective"]
        assert facts["mentor_recommendations"][0]["source_id"] == first["feedback_id"]
        assert facts["mentor_recommendations"][0]["text"] == first["text"]
        assert any(s["source"] == "unresolved_feedback" for s in facts["recommendations"])
        require(command(lead, marks, "ok", expected_version=2, state="considered"), 200)
        assert not notices(lead, project, {"mentor_feedback"})
        assert (
            other.get(
                epilogue + "/download", params={"format": "json", "expected_basis": before["basis"]}
            ).status_code
            == 409
        )
        assert len(require(other.get(notes), 200)) == 1
        url, result, criterion, material = prepare(lead, path, root)
        assert require(lead.get(notes), 200)[0]["source_current"] is False
        require(verdict(mentor, result, 5, criterion, evidence=[material]), 201)
        require(move(mentor, url, "complete", 6, result), 200)
        body = require(add(lead, route(path, child), 1, "DO_NOT_EXPORT_FREE_TEXT"), 200)
        blocker = next(
            row["id"] for row in body["execution"]["blockers"] if row["source"] == "manual"
        )
        require(resolve(lead, route(path, child), blocker, 2), 200)
        assert (
            final(
                lead,
                path,
                actual_result="Manual demo",
                received_feedback=["User reported a successful walkthrough."],
                recommendations=["Schedule an earlier integration."],
            )["status"]
            == "accepted"
        )
        after = require(other.get(epilogue), 200)
        assert after["actual_result"]["source"] == "human_statement"
        assert after["actual_result"]["source_id"] == after["outcome_id"]
        assert after["defense"] == "not_recorded" and after["submission"] is None
        report = after["retrospective"]
        assert report["original_concept"] == before["concept"]
        assert report["completed_task_ids"] == [root["id"]] and report["unfinished_task_ids"] == [
            child["id"]
        ]
        assert report["confirmed_requirement_ids"] == []
        assert (
            report["obstacles"][0]["blocker_id"] == blocker
            and report["obstacles"][0]["resolved_at"]
        )
        assert "ROUTED_" not in str(after) and "DO_NOT_EXPORT" not in str(after)
        assert {c["activity"] for c in report["contributions"]} == {"submitted", "reviewed"}
        assert {c["result_id"] for c in report["contributions"]} == {result.split("/")[-1]}
        assert all(c["result_confirmed"] for c in report["contributions"])
        assert {x["source"] for x in report["received_feedback"]} == {
            "team_statement",
            "criterion_review",
            "shared_mentor_note",
        }
        assert {x["source"] for x in report["recommendations"]} >= {"open_task", "human"}
        assert any(x["kind"] == "plan" for x in report["decisions"])
        assert report["unknown"] == []
        assert (
            require(
                other.get(
                    epilogue + "/download",
                    params={"format": "json", "expected_basis": after["basis"]},
                ),
                200,
            )
            == after
        )


def test_team_mentor_cannot_publish_or_read_after_revocation_and_marks_serialize(settings):
    with ExitStack() as stack:
        app, path, (root, child), (lead, other, mentor) = team(stack, settings, with_mentor=True)
        team_grant = grant_team(lead, mentor, path)
        url = path + "/mentor/feedback"
        project = path.rsplit("/", 1)[1]
        req = require(lead.get(path + "/requirements/verification"), 200)["items"][0][
            "requirement_id"
        ]
        for subject, target in (
            ("requirement", req),
            ("stage", root["stage"]),
            ("milestone", child["milestone_id"]),
            ("project", project),
        ):
            require(
                command(
                    mentor,
                    url,
                    subject,
                    kind="comment",
                    text="Scope " + subject,
                    subject=subject,
                    target=target,
                ),
                201,
            )
        note = add_note(mentor, path, child, kind="change_request")
        assert len(require(mentor.get(url), 200)) == 5
        assert notices(other, project, {"mentor_feedback"})
        with ThreadPoolExecutor(max_workers=2) as pool:
            marks = url + "/" + note["feedback_id"] + "/marks"
            futures = [
                pool.submit(command, person, marks, key, expected_version=1, state=key)
                for person, key in ((lead, "needs_decision"), (other, "considered"))
            ]
            assert sorted(f.result().status_code for f in futures) == [200, 409]
        require(command(lead, team_grant + "/revoke", "withdraw", expected_version=2), 200)
        assert require(mentor.get(url), 200) == []
        add_note(mentor, path, child, status=404, kind="change_request")
        assert len(require(other.get(url), 200)) == 5
        assert mentor.get(path + "/defense/epilogue").status_code == 404
        assert all(r["status"] != "done" for r in require(other.get(path + "/plan"), 200)["tasks"])


def test_v40_rollback_preserves_routed_question_and_replay(settings, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 39)
        app = create_app(settings)
        with browser(app) as lead, browser(app) as member:
            register(lead, "lead")
            register(member, "member")
            path, _, _ = materialize(lead, member=member)
            question = require(
                command(
                    member, path + "/mentor/questions", "q", text="Retain this routed question."
                ),
                201,
            )
            cookie = member.cookies
        db = app.state.auth.database
    with monkeypatch.context() as failed:
        failed.setattr(
            store, "MENTOR_FEEDBACK_SCHEMA", (*store.MENTOR_FEEDBACK_SCHEMA, "INVALID SQL")
        )
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (39,)
        assert not c.execute(
            "SELECT 1 FROM sqlite_schema WHERE name LIKE 'mentor_feedback%'"
        ).fetchall()
        assert c.execute("SELECT id FROM mentor_questions").fetchone() == (question["question_id"],)
    db.initialize()
    db.initialize()
    with browser(create_app(settings)) as restored:
        restored.cookies.update(cookie)
        assert require(restored.get(path + "/mentor/questions"), 200) == [question]
        assert require(restored.get(path + "/mentor/feedback"), 200) == []
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert repo.connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not repo.connection.execute("PRAGMA foreign_key_check").fetchall()
