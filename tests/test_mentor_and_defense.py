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


def test_epilogue_records_human_completion_and_versioned_private_download(settings):
    from test_conversations import messages, send, spaces
    from test_execution import decision, route
    from test_governance import activate_collective, votes
    from test_hako import run
    from test_hako_dialogue import setup_dialogue
    from test_planning import before_event

    app, jobs, fake, worker = setup_dialogue(settings)
    app.state.planning.clock = before_event
    jobs.planning_clock = before_event
    with browser(app) as lead, browser(app) as member, browser(app) as outside:
        register(lead, "lead")
        register(member, "member")
        register(outside, "outside")
        path, approved, (root, child) = materialize(lead, member=member)
        base = path + "/defense"
        governance = path + "/governance"
        address = base + "/epilogue"
        assert outside.get(address).status_code == 404
        private = messages(path, spaces(member, path)["private"])
        require(send(member, private, "private", "ONLY_PRIVATE_CONTENT"), 201)
        require(decision(lead, route(path, root), "defer", 1, reason="PRIVATE_CHANGE_REASON"), 200)
        working = require(member.get(address), 200)
        assert working["state"] == "working" and working["outcome_id"] is None
        assert working["plan_id"] == approved["id"] and working["submission"] is None
        assert working["confirmed_readiness"] == "unconfirmed"
        assert {task["id"] for task in working["tasks"]} == {root["id"], child["id"]}
        assert working["concept"]["name"] and working["concept"]["id"]
        assert [
            (event["kind"], event["task_id"], event["task_version"])
            for event in working["route_changes"]
        ] == [("deferred", root["id"], 2)]
        assert "PRIVATE_CHANGE_REASON" not in str(working)

        draft = require(
            member.get(
                address + "/download", params={"format": "json", "expected_basis": working["basis"]}
            ),
            200,
        )
        assert draft == working
        assert "ONLY_PRIVATE_CONTENT" not in str(draft)
        delivery = require(lead.get(base), 200)
        submission = offer(
            lead,
            governance,
            "submit",
            "submit_project",
            {
                "expected_plan_id": delivery["plan_id"],
                "expected_requirements_revision_id": delivery["requirements_revision_id"],
                "expected_basis": delivery["basis"],
                "claimed_readiness": "partial",
                "notes": "Explicit partial submission",
            },
        )
        assert submission["status"] == "accepted"
        published = require(lead.get(address), 200)
        assert published["submission"]["submission_id"] == submission["result_ref"]
        assert published["basis"] != working["basis"]
        assert activate_collective([lead, member], governance)["status"] == "accepted"

        proposal = offer(
            lead,
            governance,
            "finalize",
            "finalize_project",
            {
                "expected_basis": published["basis"],
                "defense": "confirmed_by_user",
                "notes": "User recorded the presentation. Some tasks remain unfinished.",
            },
        )
        proposal = votes([lead, member], governance, proposal, ["yes", "yes"], "finish")
        assert proposal["status"] == "accepted"
        final = require(member.get(address), 200)
        assert final["state"] == "completed" and final["outcome_id"] == proposal["result_ref"]
        assert final["defense"] == "confirmed_by_user"
        assert final["submission"]["claimed_readiness"] == "partial"
        assert final["confirmed_readiness"] == "unconfirmed"
        assert final["basis"] != published["basis"]
        assert final["tasks"] == published["tasks"]
        assert all(task["status"] != "done" for task in final["tasks"])
        for basis, code in ((working["basis"], 409), (final["basis"], 200)):
            artifact = member.get(
                address + "/download", params={"format": "markdown", "expected_basis": basis}
            )
            assert artifact.status_code == code, artifact.text
        assert artifact.headers["cache-control"] == "no-store"
        assert artifact.headers["content-disposition"].endswith('.md"')
        assert "ONLY_PRIVATE_CONTENT" not in artifact.text
        assert not run(worker)
        assert not fake.await_count


def test_archive_is_read_only_until_explicit_teamlead_restore(settings):
    from test_conversations import messages, send, spaces
    from test_external_processing import set_choice
    from test_governance import activate_collective, votes
    from test_hako import run
    from test_hako_dialogue import request, setup_dialogue, state_url
    from test_memberships import accept, invite
    from test_planning import before_event
    from test_sync import feed, snapshot

    app, jobs, fake, worker = setup_dialogue(settings)
    app.state.planning.clock = before_event
    jobs.planning_clock = before_event
    with browser(app) as lead, browser(app) as member, browser(app) as stranger:
        register(lead, "lead")
        register(member, "member")
        register(stranger, "stranger")
        path, _, _ = materialize(lead, member=member)
        governance = path + "/governance"
        address = path + "/defense/epilogue"
        waiting_invite = invite(lead, path)
        consent = path + "/external-processing/consent"
        set_choice(member, consent, "allow")
        assert activate_collective([lead, member], governance)["status"] == "accepted"
        before = require(lead.get(address), 200)
        finish = offer(
            lead,
            governance,
            "finish",
            "finalize_project",
            {
                "expected_basis": before["basis"],
                "defense": "not_recorded",
                "notes": "Explicit partial result.",
            },
        )
        assert (
            votes([lead, member], governance, finish, ["yes", "yes"], "finish")["status"]
            == "accepted"
        )
        url = messages(path, spaces(member, path)["private"])
        body = require(send(member, url, "before-archive", "What did we learn?"), 201)
        pending = require(request(member, url, body, "before-archive"), 202)
        plan = require(lead.get(path + "/plan"), 200)
        cursor = snapshot(member, path)["cursor"]
        archive = offer(
            member, governance, "archive", "archive_project", {"expected_archive_version": 0}
        )
        assert (
            votes([lead, member], governance, archive, ["yes", "yes"], "archive")["status"]
            == "accepted"
        )
        archived = require(member.get(address), 200)
        assert archived["archived_at"] and archived["archive_version"] == 1
        assert any(
            event["kind"] == "project_changed" for event in feed(member, path, cursor)["events"]
        )
        assert require(lead.get(path + "/plan"), 200)["tasks"] == plan["tasks"]
        denied = send(member, url, "after-archive", "This must remain read-only.")
        assert require(denied, 409)["error"]["code"] == "project_archived"
        assert lead.patch(path, json={"name": "Hidden edit"}).status_code == 409
        assert stranger.get(address).status_code == 404
        assert accept(stranger, waiting_invite).status_code == 404
        assert require(member.get(state_url(url, pending)), 200)["state"] == "stale"
        assert not run(worker) and fake.await_count == 0
        assert (
            set_choice(member, consent, "withdraw", version=1, allow=False)["status"] == "refused"
        )
        restoration = address + "/restore"
        assert member.post(restoration, json={"expected_archive_version": 1}).status_code == 403
        assert lead.post(restoration, json={"expected_archive_version": 0}).status_code == 409
        resumed = require(lead.post(restoration, json={"expected_archive_version": 1}), 200)
        assert resumed["archived_at"] is None and resumed["archive_version"] == 2
        assert resumed["basis"] == archived["basis"]
        assert resumed["outcome_id"] == archived["outcome_id"]
        assert accept(stranger, waiting_invite).status_code == 200
        assert send(member, url, "after-restore", "Continue manually.").status_code == 201


def test_defense_audit_uses_current_evidence_and_scoped_access(settings, monkeypatch):
    from test_execution import add, decision, resolve, route
    from test_planning import before_event
    from test_verification import critical_plan

    import backend.api.defense as defense_api

    now = datetime.fromisoformat("2026-12-11T11:00:00+05:00").timestamp()
    monkeypatch.setattr(defense_api, "time", lambda: now)
    app = create_app(settings)
    app.state.planning.clock = before_event
    with browser(app) as lead, browser(app) as member, browser(app) as outsider:
        register(lead, "lead")
        reviewer = register(member, "member").json()["id"]
        register(outsider, "other")
        path, _, (task, _) = materialize(lead, member=member, change=critical_plan(lead, reviewer))
        endpoint = path + "/defense/audit"
        assert outsider.get(endpoint).status_code == 404
        before = require(member.get(endpoint), 200)
        assert before["submission"]["seconds_remaining"] == 3600
        assert before["defense"]["seconds_remaining"] == 7200
        assert before["confirmed_readiness"] == "unconfirmed"
        assert before["unconfirmed_mandatory_requirements"]
        assert before["critical_blockers"] == []
        assert before["suggested_priority"] == "stabilize_demo"
        assert "reproduce_demo_and_attach_evidence" in before["checks"]

        url = route(path, task)
        require(decision(lead, url, "start", 1), 200)
        card = require(add(lead, url, 2, "SYNTHETIC_BLOCKER_BODY"), 200)
        during = require(member.get(endpoint), 200)
        assert during["critical_blockers"] == [{"task_id": task["id"], "task_version": 3}]
        assert during["basis"] != before["basis"]
        epilogue = require(lead.get(path + "/defense/epilogue"), 200)
        assert task["id"] in epilogue["unresolved_blocker_task_ids"]
        assert during["checks"][0] == "resolve_critical_blockers"
        assert "SYNTHETIC_BLOCKER_BODY" not in str(during)

        blocker = card["execution"]["blockers"][0]["id"]
        require(resolve(lead, url, blocker, 3), 200)
        after = require(member.get(endpoint), 200)
        assert after["critical_blockers"] == []
        assert after["confirmed_readiness"] == "unconfirmed"


def test_defense_packages_follow_actual_responsibility_and_stale_claims(settings):
    from test_execution import decision, route
    from test_results import reviewer_plan

    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as outsider:
        register(lead, "lead")
        reviewer = register(member, "member").json()["id"]
        register(outsider, "other")

        def assign(path, req, owner, plan):
            reviewer_plan(lead, reviewer)(path, req, owner, plan)
            roster = require(lead.get(path + "/members"), 200)
            plan["tasks"][1]["assignee_membership_id"] = next(
                row["id"] for row in roster if row["user_id"] == reviewer
            )

        path, _, (root, child) = materialize(lead, member=member, change=assign)
        address = path + "/defense/package"
        assert outsider.get(address, params={"scope": "team"}).status_code == 404
        personal = {"scope": "private"}
        first = require(lead.get(address, params=personal), 200)
        second = require(member.get(address, params=personal), 200)
        team = require(member.get(address, params={"scope": "team"}), 200)
        assert [row["id"] for row in first["tasks"]] == [root["id"]]
        assert [row["id"] for row in second["tasks"]] == [child["id"]]
        assert [row["id"] for row in team["tasks"]] == [root["id"], child["id"]]
        assert first["results"] == second["results"] == team["results"] == []
        assert first["confirmed_readiness"] == "unconfirmed"

        download = address + "/download"
        params = dict(personal, expected_basis=first["basis"])
        assert member.get(download, params=params).status_code == 409
        file = lead.get(download, params=params)
        assert file.headers["cache-control"] == "no-store"
        assert require(file, 200) == first
        require(decision(lead, route(path, root), "defer", 1), 200)
        assert lead.get(download, params=params).status_code == 409
