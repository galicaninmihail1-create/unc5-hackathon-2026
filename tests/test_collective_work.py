"""An elected team runs a manual project after the physical lead has left."""

from datetime import datetime

from test_auth import browser, register
from test_cases import draft, item, manual, publish
from test_governance import action, activate_collective, command, offer, votes
from test_hako import Fake, first_job, review, run, start
from test_hako_proactive import DEFENSE, notices
from test_launch import assignment, make_passport, option, write_roles
from test_lobby import confirm, joined, save_event, save_skills, snapshot
from test_memberships import create
from test_planning import approve, content, create_app, enabled, save
from test_results import move, verdict
from test_verification import prepare, proof, require

from backend.services import hako_proactive
from backend.services.hako_worker import Worker


def team_vote(clients, path, key, kind, payload, *, acceptors=(), outcome="accepted"):
    gov = path + "/governance"
    proposal = offer(clients[-1], gov, key, kind, payload)
    assert proposal["status"] == "pending" and proposal["yes"] == 0
    proposal = votes(clients, gov, proposal, ["yes"] * len(clients), key)
    for i, person in enumerate(acceptors):
        assert proposal["status"] == "pending", proposal
        proposal = action(person, gov, proposal, "responsibility", f"participate-{key}-{i}")
    assert proposal["status"] == outcome, proposal
    return proposal


def test_collective_drafts_proofs_and_archive_roundtrip_without_tl(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as owner, browser(app) as reviewer:
        for i, client in enumerate((lead, owner, reviewer)):
            register(client, f"peer{i}")
        path = create(lead)
        workers = [joined(lead, user, path) for user in (owner, reviewer)]
        a, b = [m["id"] for m in workers]
        clients = [owner, reviewer]
        gov = path + "/governance"
        assert activate_collective([lead, *clients], gov)["status"] == "accepted"
        team_vote(
            clients + [lead],
            path,
            "transfer",
            "ownership",
            {"recipient_id": a, "reason": "The original lead is leaving"},
            acceptors=[owner],
        )
        assert lead.post(path + "/leave").status_code == 204
        assert save_event(reviewer, path, expected_participants=2).status_code == 403
        require(save_event(owner, path, expected_participants=2), 200)
        for person in clients:
            require(save_skills(person, path), 200)
        case = manual(owner, path)
        require(draft(reviewer, path, case, [item(case)]), 200)
        assert publish(owner, path, case).status_code == 403
        team_vote(
            clients,
            path,
            "requirements",
            "requirements",
            {"case_version_id": case["id"], "expected_version": 1, "reason": "Confirm source"},
        )
        summary = require(owner.get(path + "/requirements/verification"), 200)
        req = summary["items"][0]["requirement_id"]
        roster = snapshot(owner, path)
        assert confirm(owner, path, roster["lobby_version"]).status_code == 403
        team_vote(
            clients,
            path,
            "roster",
            "roles",
            {
                "field": "roster",
                "expected_version": roster["lobby_version"],
                "reason": "Confirmed people",
            },
        )
        assert snapshot(reviewer, path)["confirmation_status"] == "confirmed"

        assignments = [assignment(m, req) for m in workers]
        require(write_roles(reviewer, path, assignments), 200)
        decision = {"expected_version": 1, "reason": "Reviewed by both"}
        team_vote(clients, path, "roles", "roles", decision, acceptors=clients)
        concept = require(
            reviewer.put(
                path + "/concepts",
                json={"expected_version": 0, "concepts": [option(req), option(req, "Second")]},
            ),
            200,
        )
        team_vote(
            clients,
            path,
            "choose",
            "concept",
            decision | {"concept_id": concept["data"]["concepts"][0]["id"]},
        )
        team_vote(
            clients,
            path,
            "refine",
            "roles_reconfirm",
            decision | {"expected_version": 2},
            acceptors=clients,
        )
        require(make_passport(owner, path, req), 200)
        passport = team_vote(clients, path, "passport", "passport", decision)["result_ref"]
        plan = content(a, req)
        for task in plan["tasks"]:
            task.update(reviewer_membership_id=b, confirmation_policy="reviewer")
        require(save(reviewer, path, passport, plan), 200)
        assert approve(owner, path).status_code == 403
        team_vote(
            clients,
            path,
            "plan",
            "plan",
            decision | {"accepted_risk_reason": "Window reviewed by the team"},
            acceptors=[owner],
        )
        tasks = require(owner.get(path + "/plan"), 200)["tasks"]
        facts = []
        for task in tasks:
            url, result, criterion, material = prepare(owner, path, task)
            assert verdict(owner, result, 5, criterion, evidence=[material]).status_code == 403
            require(verdict(reviewer, result, 5, criterion, evidence=[material]), 201)
            done = require(move(reviewer, url, "complete", 6, result), 200)
            assert done["status"] == "done"
            facts.append(proof(task, result, criterion, material))
        target = path + "/requirements/" + req + "/confirmations"
        verification = {
            "revision_id": summary["revision_id"],
            "expected_version": 0,
            "decision": "confirmed",
            "method": "Read saved artifacts",
            "reason": "Coverage confirmed",
            "proofs": facts,
        }
        assert command(owner, target, "direct", **verification).status_code == 403
        action_data = verification | {"field": "verification", "requirement_id": req}
        invalid = team_vote(
            clients,
            path,
            "bad-proof",
            "requirements",
            action_data | {"proofs": []},
            outcome="blocked",
        )
        assert invalid["error_code"] == "requirement_proof_required"
        team_vote(clients, path, "verify", "requirements", action_data)
        verified = require(owner.get(path + "/requirements/verification"), 200)
        assert verified["items"][0]["state"] == "confirmed"
        point = tasks[-1]["milestone_id"]
        check = {"method": "Inspect README", "proof": facts[-1]}
        milestone = path + "/plan/milestones/" + point
        payload = {
            "expected_version": 0,
            "plan_id": tasks[-1]["plan_id"],
            "reason": "Check artifact",
            "tasks": [
                {k: facts[-1][k] for k in ("task_id", "result_id", "result_version")}
                | {"task_version": 7}
            ],
            "criteria": [check | {"item": "Opens locally"}],
            "artifacts": [check | {"item": "README"}],
            "requirement_versions": {req: 1},
        }
        assert (
            command(owner, milestone + "/confirmations", "direct-point", **payload).status_code
            == 403
        )
        team_vote(
            clients, path, "point", "plan", payload | {"field": "milestone", "milestone_id": point}
        )
        assert require(owner.get(milestone), 200)["state"] == "confirmed"

        project = path.rsplit("/", 1)[-1]
        tick = int(datetime.fromisoformat("2026-12-11T11:05:00+05:00").timestamp())
        for _ in range(2):
            hako_proactive.scan(app.state.auth.database, settings, now=tick)
            for person in clients:
                assert [n["kind"] for n in notices(person, project, DEFENSE)] == [
                    "defense_review_due"
                ]
        epilogue = path + "/defense/epilogue"
        before = require(owner.get(epilogue), 200)
        team_vote(
            clients,
            path,
            "finish",
            "finalize_project",
            {"expected_basis": before["basis"], "defense": "not_recorded", "notes": "Shared work"},
        )
        archived = team_vote(
            clients, path, "archive", "archive_project", {"expected_archive_version": 0}
        )
        assert require(reviewer.get(epilogue), 200)["archived_at"]
        assert (
            owner.post(epilogue + "/restore", json={"expected_archive_version": 1}).status_code
            == 403
        )
        duplicate = command(
            owner,
            gov + "/proposals",
            "second-archive",
            decision_kind="archive_project",
            expected_version=require(owner.get(gov), 200)["version"],
            payload={"expected_archive_version": 1},
        )
        assert require(duplicate, 409)["error"]["code"] == "project_archived"
        old = f"{gov}/proposals/{archived['proposal_id']}/votes"
        assert (
            command(
                owner, old, "old-vote", expected_version=archived["version"], vote="yes"
            ).status_code
            == 409
        )
        team_vote(
            clients,
            path,
            "resume",
            "archive_project",
            {"field": "restore", "expected_archive_version": 1},
        )
        after = require(owner.get(epilogue), 200)
        assert after["archived_at"] is None and after["archive_version"] == 2
        assert after["confirmed_readiness"] == before["confirmed_readiness"]


def test_collective_shared_suggestion_has_no_approval_effect_and_expires_on_turnover(settings):
    app, _ = enabled(settings)
    fake = Fake()
    worker = Worker.for_local_provider(app.state.hako_jobs, fake)
    with browser(app) as lead, browser(app) as owner, browser(app) as peer:
        for i, client in enumerate((lead, owner, peer)):
            register(client, f"draft{i}")
        path = create(lead)
        member = joined(lead, owner, path)
        joined(lead, peer, path)
        clients = [lead, owner, peer]
        assert activate_collective(clients, path + "/governance")["status"] == "accepted"
        team_vote(
            [owner, peer, lead],
            path,
            "transfer",
            "ownership",
            {"recipient_id": member["id"], "reason": "The original lead is leaving"},
            acceptors=[owner],
        )
        assert lead.post(path + "/leave").status_code == 204
        case = manual(owner, path)
        job = first_job(peer, path)
        assert job["state"] == "queued"
        for _ in range(2):
            assert require(start(peer, path, case), 202)["id"] == job["id"]
        assert peer.post(path + "/jobs/" + job["id"] + "/cancel").status_code == 403
        assert run(worker)
        assert first_job(owner, path)["state"] == "succeeded"
        assert snapshot(peer, path)["has_case_proposals"]
        assert require(start(peer, path, case, "again"), 202)["id"] == job["id"]
        proposal = require(peer.get(path + "/proposals"), 200)[0]
        assert require(review(peer, path, proposal), 200)["review_status"] == "accepted"
        state = require(owner.get(path + "/requirements"), 200)
        assert (
            state["draft"]["items"][0]["review_status"] == "pending" and state["approved"] is None
        )
        new = require(start(peer, path, case, "again-new", force=True), 202)
        assert new["state"] == "queued"
        assert peer.post(path + "/leave").status_code == 204
        assert peer.get(path + "/jobs").status_code == 404
        assert first_job(owner, path)["state"] == "stale"
        run(worker)
        assert len(fake.calls) == 1


def test_collective_reviewer_can_request_but_not_substitute_critical_check(settings):
    from test_execution import materialize
    from test_verification import CriticalFake, critical_plan

    app, _ = enabled(settings)
    with browser(app) as lead, browser(app) as peer:
        register(lead, "lead")
        user = register(peer, "peer").json()
        path, _, (task, _) = materialize(lead, member=peer, change=critical_plan(lead, user["id"]))
        url, result, criterion, material = prepare(lead, path, task)
        check = result + "/critical-review"
        assert command(peer, check, "before", expected_version=5).status_code == 403
        assert activate_collective([lead, peer], path + "/governance")["status"] == "accepted"
        assert require(command(peer, check, "check", expected_version=5), 202)["state"] == "queued"
        provider = CriticalFake()
        assert run(Worker.for_local_provider(app.state.hako_jobs, provider))
        assessment = require(peer.get(check), 200)
        assert assessment["state"] == "completed" and len(provider.calls) == 1
        decision = {
            "proposal_id": assessment["proposal_id"],
            "limitations": ["Human check still needed"],
            "addressed_findings": {criterion: "Read local evidence"},
        }
        assert move(peer, url, "complete", 5, result, critical_review=decision).status_code == 409
        require(
            verdict(
                peer,
                result,
                5,
                criterion,
                evidence=[material],
                verification_kind="documented_check",
            ),
            201,
        )
        assert (
            require(move(peer, url, "complete", 6, result, critical_review=decision), 200)["status"]
            == "done"
        )
