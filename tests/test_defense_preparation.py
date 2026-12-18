"""An evidence-based preflight and a voluntary presentation through the real HTTP flows."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime

import pytest
from test_auth import browser, register
from test_conversations import messages, send, spaces
from test_execution import materialize, route
from test_governance import activate_collective, command, offer, votes
from test_hako_proactive import DEFENSE, notices
from test_lobby import save_event
from test_package_handoffs import confirm, synthetic
from test_planning import BEGIN, create_app
from test_results import move, verdict, write
from test_verification import prepare, proof, require
from test_work_support import problem, team

from backend.services import hako_proactive


def tick(app, settings, when="2026-12-11T06:25:00Z"):
    now = int(datetime.fromisoformat(when).timestamp())
    hako_proactive.scan(app.state.auth.database, settings, now=now)


def read(client, path):
    return require(client.get(path + "/defense/format"), 200)


def choose(client, path, willing=True, version=0):
    return require(
        client.put(
            path + "/defense/participation", json={"expected_version": version, "willing": willing}
        ),
        200,
    )


def propose(client, path, kind, ids, key):
    return offer(
        client,
        path + "/governance",
        key,
        "defense_format",
        {
            "expected_basis": read(client, path)["basis"],
            "format": kind,
            "speaker_ids": ids,
            "duration_minutes": 8,
            "instructions": "One demo and time for questions",
        },
    )


def test_format_question_is_scoped_deduplicated_and_never_acts_as_consent(settings):
    with ExitStack() as stack:
        app, path, tasks, (lead, member, visitor) = team(stack, settings)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: tick(app, settings), range(2)))
        initial = read(lead, path)
        q = initial["active_question_id"]
        assert q and initial["selection"]["status"] == "unknown"
        prompt = next(
            item
            for item in require(lead.get(path + "/mini-dialogues"), 200)
            if item["question_id"] == q
        )
        assert {o["option_id"] for o in prompt["options"]} == {"each", "single", "several", "help"}
        assert initial["candidates"] == [] and initial["allowed_actions"] == []
        assert read(member, path)["active_question_id"] is None
        assert visitor.get(path + "/defense/format").status_code == 404
        private = messages(path, spaces(lead, path)["private"])
        assert [m["id"] for m in require(lead.get(private), 200)["messages"]].count(q) == 1
        require(
            send(lead, private, "answer-format", "ONLY_IN_PRIVATE_ASKING_FOR_HELP", reply_to=q), 201
        )
        tick(app, settings)
        assert not read(lead, path)["active_question_id"]
        assert read(lead, path)["candidates"] == []
        governance = path + "/governance"
        body = {
            "expected_basis": initial["basis"],
            "format": "single",
            "speaker_ids": [tasks[1]["assignee_membership_id"]],
        }
        require(
            command(
                lead,
                governance + "/proposals",
                "absent",
                decision_kind="defense_format",
                payload=body,
                expected_version=0,
            ),
            409,
        )
        choose(member, path, False)
        assert read(lead, path)["candidates"] == []
        assert read(lead, path)["basis"] == initial["basis"]
        choose(member, path, True, 1)
        assert [r["member_id"] for r in read(lead, path)["candidates"]] == body["speaker_ids"]
        assert "ONLY_IN_PRIVATE" not in str(read(member, path))
        assert (
            "ONLY_IN_PRIVATE" not in member.get(messages(path, spaces(member, path)["team"])).text
        )


@pytest.mark.parametrize("kind", ["single", "several", "each"])
def test_consent_bound_format_changes_only_the_relevant_package_and_revocation_is_final(
    settings, kind
):
    with ExitStack() as stack:
        app, path, source, dest, lead, member, mentor = synthetic(stack, settings)
        result = confirm(lead, member, path, source)
        owner, other = source["assignee_membership_id"], dest["assignee_membership_id"]
        for person in (lead, member):
            choose(person, path)
        assert mentor.get(path + "/defense/format").status_code == 404
        assert read(member, path)["candidates"] == []
        by_id = {row["member_id"]: row for row in read(lead, path)["candidates"]}
        assert by_id[owner]["confirmed_result_ids"] == [result]
        assert by_id[other]["confirmed_result_ids"] == []
        selected = [other] if kind == "single" else [other, owner]
        decision = propose(lead, path, kind, selected, "select")
        assert decision["status"] == "accepted"
        url = path + "/defense/package"
        first, second, public = [
            require(p.get(url, params={"scope": scope}), 200)
            for p, scope in [(lead, "private"), (member, "private"), (member, "team")]
        ]
        assert first["speaker"] == (kind != "single") and second["speaker"]
        assert first["presentation"] == second["presentation"] == public["presentation"]
        assert public["speaker"] is None
        assert first["presentation"]["speaker_ids"] == selected
        assert first["presentation"]["decision_id"] == decision["proposal_id"]
        assert first["presentation"]["duration_minutes"] == 8
        assert first["brief"]["concept"] == second["brief"]["concept"]
        assert first["brief"]["evidence"][0]["result_id"] == result
        assert second["brief"]["evidence"] == []
        assert [r["id"] for r in second["tasks"]] == [dest["id"]]
        tick(app, settings)
        assert not read(lead, path)["active_question_id"]
        choose(member, path, False, 1)
        assert read(lead, path)["selection"]["status"] == "needs_review"
        assert not read(lead, path)["selection"]["speaker_ids"]
        assert (
            lead.get(
                url + "/download", params={"scope": "private", "expected_basis": first["basis"]}
            ).status_code
            == 409
        )
        choose(member, path, True, 2)
        assert read(lead, path)["selection"]["status"] == "needs_review"
        assert (
            require(lead.get(path + "/governance/proposals/" + decision["proposal_id"]), 200)[
                "payload"
            ]
            == {}
        )
        tick(app, settings)
        assert read(lead, path)["active_question_id"]


def test_collective_presentation_invalidates_an_unfinished_vote_and_rechecks_the_schedule(settings):
    with ExitStack() as stack:
        app, path, tasks, (lead, member, _) = team(stack, settings)
        g = path + "/governance"
        activate_collective([lead, member], g)
        me = tasks[1]["assignee_membership_id"]
        choose(member, path)
        earlier = propose(member, path, "single", [me], "collective-presentation")
        assert earlier["status"] == "pending"
        choose(member, path, False, 1)
        stale = require(lead.get(g + "/proposals/" + earlier["proposal_id"]), 200)
        assert stale["status"] == "stale" and not stale["payload"]
        choose(member, path, True, 2)
        current = propose(lead, path, "single", [me], "retry")
        decision = votes([lead, member], g, current, ["yes", "yes"], "speak")
        assert decision["status"] == "accepted"
        assert read(member, path)["selection"]["status"] == "agreed"
        require(save_event(lead, path, version=1, defense_at="2026-12-11T09:30:00Z"), 200)
        assert read(lead, path)["selection"]["status"] == "needs_review"
        tick(app, settings, "2026-12-11T09:10:00Z")
        assert read(member, path)["active_question_id"] and read(lead, path)["active_question_id"]


def test_adaptive_review_uses_real_runs_reserves_resources_and_cancels_without_deadlines(
    settings, monkeypatch
):
    from backend.api import defense as api

    with ExitStack() as stack:
        app, path, source, dest, lead, member, _ = synthetic(stack, settings)
        project = path.split("/")[-1]
        monkeypatch.setattr(api, "time", lambda: BEGIN.timestamp())
        endpoint = path + "/defense/audit"
        result = require(member.get(endpoint), 200)
        facts = result["evidence"]
        assert facts["remaining_reserve_minutes"]["demo_preparation"] == 10
        assert facts["missing_integration_milestone_ids"] == [dest["milestone_id"]]
        assert not facts["verified_run_ids"] and facts["open_critical_task_ids"] == [dest["id"]]
        assert "интеграционные" in facts["manual_checks"][0]
        problem(lead, route(path, source), "tool_exhausted")
        changed = require(member.get(endpoint), 200)
        assert changed["basis"] != result["basis"]
        assert changed["evidence"]["resource_blocked_task_ids"] == [source["id"]]
        assert changed["suggested_priority"] == "stabilize_demo"
        tick(app, replace(settings, hako_defense_audit_lead_seconds=120))
        assert not notices(lead, project, DEFENSE)
        tick(app, settings)
        before = read(lead, path)["active_question_id"]
        assert before and notices(lead, project, DEFENSE)
        require(save_event(lead, path, version=1, defense_at=None, submission_deadline=None), 200)
        assert not notices(lead, project, DEFENSE)
        tick(app, settings)
        assert not read(lead, path)["active_question_id"] and not notices(lead, project, DEFENSE)
        assert (
            send(
                lead,
                messages(path, spaces(lead, path)["private"]),
                "expired",
                "Too late",
                reply_to=before,
            ).status_code
            == 409
        )
        assert require(lead.get(endpoint), 200)["defense"]["at"] is None


def test_ready_project_can_start_early_but_does_not_create_a_practice_session(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (task, _) = materialize(lead)
        project = path.split("/")[-1]
        when = "2026-12-10T09:15:00Z"
        tick(app, settings, when)
        assert not notices(lead, project, DEFENSE)
        url, result, criterion, material = prepare(lead, path, task)
        require(verdict(lead, result, 5, criterion, evidence=[material]), 201)
        require(move(lead, url, "complete", 6, result), 200)
        overview = require(lead.get(path + "/requirements/verification"), 200)
        req = overview["items"][0]["requirement_id"]
        require(
            write(
                lead,
                path + "/requirements/" + req + "/confirmations",
                "verified",
                revision_id=overview["revision_id"],
                expected_version=0,
                decision="confirmed",
                method="Manual",
                reason="Observed",
                proofs=[proof(task, result, criterion, material)],
            ),
            201,
        )
        assert (
            require(lead.get(path + "/defense/audit"), 200)["suggested_priority"]
            == "offer_voluntary_practice"
        )
        tick(app, settings, when)
        notice = notices(lead, project, DEFENSE)
        assert len(notice) == 1 and read(lead, path)["active_question_id"]
        tick(app, settings, "2026-12-10T09:45:00Z")
        assert notices(lead, project, DEFENSE) == notice
        with app.state.auth.database.transaction() as repo:
            assert not repo.connection.execute(
                "SELECT id FROM defense_records WHERE kind='practice'"
            ).fetchall()


def test_audit_follows_live_integration_regression_repair_and_contract_change(settings):
    from test_technical import exercise_integration

    evidence = {}

    def capture(stage, lead, path):
        if stage in {"confirmed", "negative_run", "recovered_run"}:
            evidence[stage] = require(lead.get(path + "/defense/audit"), 200)["evidence"]

    app = create_app(settings)
    with browser(app) as lead, browser(app) as reviewer:
        path, point, contract, run = exercise_integration(
            lead, reviewer, negative=True, inspect_work=capture
        )
        initial = evidence["confirmed"]
        assert initial["verified_run_ids"] == [run["id"]]
        assert contract["id"] in initial["architecture_revision_ids"]
        assert initial["main_scenario_ids"] and initial["artifact_revision_ids"]
        assert not initial["missing_integration_milestone_ids"]
        assert evidence["negative_run"]["missing_integration_milestone_ids"] == [
            point.split("/")[-1]
        ]
        assert evidence["negative_run"]["verified_run_ids"] == []
        assert evidence["recovered_run"]["verified_run_ids"]
        assert run["id"] not in evidence["recovered_run"]["verified_run_ids"]
        later = require(lead.get(path + "/defense/audit"), 200)["evidence"]
        assert (
            later["verified_run_ids"] == []
            and contract["id"] not in later["architecture_revision_ids"]
        )
