import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Event
from uuid import uuid4

import pytest
from test_auth import browser, register
from test_cases import draft, item, manual, publish
from test_hako import enabled, first_job, review, run
from test_lobby import joined, save_event, save_skills, snapshot
from test_memberships import create

from backend.ai.case_analysis import AnalysisReply
from backend.api.auth import COOKIE
from backend.database import store
from backend.database.cases import CASE_SCHEMA
from backend.database.hako import HAKO_SCHEMA
from backend.database.identity import IDENTITY_SCHEMA
from backend.database.lobby import LOBBY_SCHEMA
from backend.database.membership import MEMBERSHIP_SCHEMA
from backend.database.store import SCHEMA, Database
from backend.main import create_app
from backend.services.hako_worker import Worker


def initialize(lead, name="Launch project", *, member=None, mentor=None, member_availability=None):
    path = create(lead, name)
    assert save_event(lead, path, expected_participants=2 if member else 1).status_code == 200
    assert (
        save_skills(
            lead, path, private_constraints="PRIVATE", planning_constraints="LEAD ONLY"
        ).status_code
        == 200
    )
    if member:
        joined(lead, member, path)
        assert save_skills(member, path, availability=member_availability or []).status_code == 200
    if mentor:
        joined(lead, mentor, path, "mentor")
    case = manual(lead, path)
    assert draft(lead, path, case, [item(case)]).status_code == 200
    approved = publish(lead, path, case)
    assert approved.status_code == 200
    roster = snapshot(lead, path)
    confirmation = lead.post(
        path + "/lobby/confirm-team",
        json={
            "expected_version": roster["lobby_version"],
            "reason": "Roster checked",
        },
    )
    assert confirmation.status_code == 200
    members = lead.get(path + "/members").json()
    return path, case, approved.json()["items"][0]["id"], members


def assignment(m, req, **extra):
    return {
        "membership_id": m["id"],
        "primary": "Backend",
        "additional": ["QA"],
        "responsibilities": ["Implement API"],
        "deliverables": ["Verified endpoint"],
        "required_skills": ["Python"],
        "requirement_ids": [req],
        "rationale": "Alignment with preferred direction",
        "evidence_fields": ["preferred_directions"],
        "risks": ["Time to learn"],
    } | extra


def option(req, name="Planner", **extra):
    return {
        "name": name,
        "idea": "Coordinate work",
        "problem": "Lack of coordination",
        "audience": "Teams",
        "solution": "Manual workspace",
        "value": "Fewer missed steps",
        "scenario": "Read a task and verify progress",
        "mvp": [
            {"name": "README page " + name, "requirement_ids": [req], "verification": "Open README"}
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
    } | extra


def write_roles(client, path, assignments, version=0, phase="preliminary"):
    return client.put(
        path + "/working-roles/draft",
        json={
            "expected_version": version,
            "phase": phase,
            "assignments": assignments,
        },
    )


def decide(client, path, endpoint, version, key="decide", reason="Human selection"):
    return client.post(
        path + endpoint,
        headers={"Idempotency-Key": key},
        json={
            "reason": reason,
            "expected_version": version,
        },
    )


def preliminary(lead, path, req, members):
    response = write_roles(lead, path, [assignment(m, req) for m in members])
    assert response.status_code == 200, response.text
    result = decide(lead, path, "/working-roles/approve", response.json()["version"], "preliminary")
    assert result.status_code == 200, result.text
    return result.json()


def select(lead, path, req):
    alternatives = lead.put(
        path + "/concepts",
        json={
            "expected_version": 0,
            "concepts": [
                option(req),
                option(req, "Notebook"),
            ],
        },
    )
    assert alternatives.status_code == 200, alternatives.text
    data = alternatives.json()
    concept, alternative = data["data"]["concepts"]
    endpoint = "/concepts/" + concept["id"] + "/select"
    chosen = decide(lead, path, endpoint, data["version"], "selection")
    assert chosen.status_code == 200, chosen.text
    assert decide(lead, path, endpoint, data["version"], "selection").json() == chosen.json()
    assert chosen.json()["data"]["declined_ids"] == [alternative["id"]]
    return chosen.json()


def make_passport(lead, path, req, version=0):
    return lead.put(
        path + "/passport/draft",
        json={
            "expected_version": version,
            "delivery_format": "Repository and demo",
            "success_criteria": [{"requirement_id": req, "check": "Verify published README"}],
            "excluded_features": ["Notifications"],
            "evidence_limits": ["Prototype only"],
        },
    )


def start_launch(lead, path, case, endpoint, key="job"):
    return lead.post(
        path + endpoint,
        headers={"Idempotency-Key": key},
        json={
            "case_version_id": case["id"],
        },
    )


class LaunchFake:
    def __init__(self, *values):
        self.values = list(values)
        self.calls = []

    async def analyze_launch(self, operation, context, repair_code):
        self.calls.append((operation, json.loads(context), repair_code))
        return AnalysisReply(json.dumps(self.values.pop(0)))


def test_full_manual_flow_feedback_reconfirm_passport_and_restart(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, case, req, members = initialize(lead, member=member)
        roles = write_roles(lead, path, [assignment(m, req) for m in members]).json()
        assert roles["data"]["assignments"][0]["additional"] == ["QA"]
        diagnostics = roles["data"]["diagnostics"]["member_signals"]
        assert any(d["availability"] == "none" for d in diagnostics)
        assert all(d["undeclared_skills"] == ["Python"] for d in diagnostics)
        assert all(d["potential_overload"] for d in diagnostics)
        assert (
            write_roles(member, path, [assignment(m, req) for m in members], 1).status_code == 403
        )
        feedback = member.post(
            path + "/working-roles/feedback",
            headers={"Idempotency-Key": "feedback"},
            json={
                "expected_version": 1,
                "kind": "combine",
                "reason": "Pair implementation and testing",
            },
        )
        assert feedback.status_code == 200
        assert lead.get(path + "/working-roles").json()["feedback"] == [feedback.json()]
        assert (
            member.post(
                path + "/working-roles/feedback",
                headers={"Idempotency-Key": "other"},
                json={
                    "expected_version": 1,
                    "kind": "accept",
                    "reason": "Approval is not a system role",
                    "membership_id": members[0]["id"],
                },
            ).status_code
            == 422
        )
        pre = decide(lead, path, "/working-roles/approve", 1, "pre")
        assert pre.status_code == 200
        assert decide(lead, path, "/working-roles/approve", 1, "pre").json() == pre.json()
        assert (
            decide(lead, path, "/working-roles/approve", 1, "pre", "Other body").status_code == 409
        )
        chosen = select(lead, path, req)
        assert not lead.get(path + "/launch").json()["ready_for_planning"]
        refined = decide(lead, path, "/working-roles/reconfirm", pre.json()["version"], "refine")
        assert refined.status_code == 200
        assert refined.json()["basis"]["selection_id"] == chosen["id"]
        draft_passport = make_passport(lead, path, req)
        assert draft_passport.status_code == 200
        assert draft_passport.json()["data"]["requirements"][0]["id"] == req
        assert draft_passport.json()["data"]["confirmed_roster"] == sorted(m["id"] for m in members)
        final = decide(lead, path, "/passport/approve", 1, "passport")
        assert final.status_code == 200
        assert snapshot(lead, path)["ready_for_planning"]
        assert member.get(path + "/launch").json()["ready_for_planning"]
        member.put(
            "/api/v1/users/me/avatar",
            json={
                "expected_version": 0,
                "data": {"body": "orb"},
            },
        ).raise_for_status()
        assert snapshot(lead, path)["ready_for_planning"]
        assert len(lead.get(path + "/working-roles/versions").json()) == 3
        assert lead.get(path + "/concepts/versions/2").json()["data"]["declined_ids"]
        assert member.get(path + "/working-roles/versions/1").json()["feedback"] == [
            feedback.json()
        ]
        cookie = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as reopened:
        assert reopened.get(path + "/launch").json()["ready_for_planning"]
        assert reopened.get(path + "/passport").json()["approved"] == final.json()
        assert (
            draft(
                reopened, path, case, [item(case, id=req)], version=1, reason="Review"
            ).status_code
            == 200
        )
        assert publish(reopened, path, case, version=2, key="new-req").status_code == 200
        status = reopened.get(path + "/launch").json()
        assert not status["ready_for_planning"] and status["approval_needs_review"]
        assert reopened.get(path + "/passport/versions/2").json()["id"] == final.json()["id"]
        assert reopened.delete(path).status_code == 204


def test_role_validation_and_feedback_scope(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as mentor, browser(app) as outsider:
        register(lead, "lead")
        register(mentor, "mentor")
        register(outsider, "other")
        other = create(outsider)
        foreign = outsider.get(other + "/members").json()[0]
        path, _, req, members = initialize(lead)
        joined(lead, mentor, path, "mentor")
        st = snapshot(lead, path)
        assert (
            decide(lead, path, "/lobby/confirm-team", st["lobby_version"], "confirm").status_code
            == 200
        )
        ment = next(m for m in lead.get(path + "/members").json() if m["role"] == "mentor")
        for rejected in (foreign, ment, {"id": str(uuid4())}):
            assert write_roles(lead, path, [assignment(rejected, req)]).status_code == 422
        assert (
            write_roles(
                lead, path, [assignment(members[0], req, system_role="teamlead")]
            ).status_code
            == 422
        )
        assert (
            write_roles(lead, path, [assignment(members[0], req, primary="teamlead")]).status_code
            == 200
        )
        assert (
            mentor.post(
                path + "/working-roles/feedback",
                headers={"Idempotency-Key": "f"},
                json={
                    "expected_version": 1,
                    "kind": "accept",
                    "reason": "No rights",
                },
            ).status_code
            == 403
        )
        assert outsider.get(path + "/launch").status_code == 404
        assert outsider.get(path + "/concepts").status_code == 404


@pytest.mark.parametrize("reason", ["missing", "unknown", "metric"])
def test_concept_server_comparison_and_approval_validation(settings, reason):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, req, members = initialize(lead)
        preliminary(lead, path, req, members)
        if reason == "missing":
            candidate = option(
                req,
                coverage=[],
                mvp=[
                    {
                        "name": "Screen",
                        "goal": "Simplify access",
                        "verification": "Try opening screen",
                    }
                ],
            )
        elif reason == "unknown":
            candidate = option(str(uuid4()))
        else:
            candidate = option(req, probability_of_winning=98, research_verified=True)
        result = lead.put(path + "/concepts", json={"concepts": [candidate], "expected_version": 0})
        if reason == "missing":
            assert result.status_code == 200
            entry = result.json()["data"]["concepts"][0]
            assert entry["comparison"]["missing_mandatory"] == [req]
            assert decide(lead, path, "/concepts/" + entry["id"] + "/select", 1).status_code == 422
        else:
            assert result.status_code == 422


def test_all_launch_ops_use_single_worker_and_human_approval(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, members = initialize(lead)
        roles = {"assignments": [assignment(m, req) for m in members]}
        variants = {"concepts": [option(req), option(req, "Local notebook")]}
        fake = LaunchFake(roles, variants, roles)
        worker = Worker.for_local_provider(app.state.hako_jobs, fake)
        assert (
            start_launch(lead, path, case, "/working-roles/generate", "role-job").status_code == 202
        )
        assert run(worker)
        assert first_job(lead, path)["operation"] == "role_suggestion"
        lobby_status = snapshot(lead, path)
        assert lobby_status["case_analysis_status"] == "stale"
        assert lobby_status["case_analysis_job_id"] != first_job(lead, path)["id"]
        assert lobby_status["launch"]["ai_operations"]["role_suggestion"]["state"] == "succeeded"
        proposal = lead.get(path + "/proposals").json()[0]
        assert proposal["type"] == "role_suggestion" and not proposal["stale"]
        assert lead.get(path + "/working-roles").json()["draft"] is None
        accepted = review(lead, path, proposal, key="apply-roles")
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["applied_launch_id"]
        assert review(lead, path, proposal, key="apply-roles").json() == accepted.json()
        assert lead.get(path + "/working-roles").json()["approved"] is None
        assert decide(lead, path, "/working-roles/approve", 1, "confirm-roles").status_code == 200
        assert (
            start_launch(lead, path, case, "/concepts/generate", "concept-job").status_code == 202
        )
        assert run(worker)
        proposal = lead.get(path + "/proposals").json()[0]
        assert len(proposal["result"]["concepts"]) == 2
        assert review(lead, path, proposal, key="apply-concepts").status_code == 200
        current = lead.get(path + "/concepts").json()
        assert current["approved"] is None
        concept = current["draft"]["data"]["concepts"][0]
        assert (
            decide(lead, path, "/concepts/" + concept["id"] + "/select", 1, "choose").status_code
            == 200
        )
        assert (
            start_launch(lead, path, case, "/working-roles/refine", "refine-job").status_code == 202
        )
        assert run(worker)
        proposal = lead.get(path + "/proposals").json()[0]
        assert proposal["type"] == "role_refinement"
        assert review(lead, path, proposal, version=2, key="apply-refine").status_code == 200
        assert decide(lead, path, "/working-roles/approve", 3, "refined").status_code == 200
        assert "selected_concept" in fake.calls[-1][1]["untrusted_project"]
        for _, context, _ in fake.calls:
            raw = json.dumps(context)
            assert "PRIVATE" not in raw and "LEAD ONLY" not in raw
        assert not snapshot(lead, path)["ready_for_planning"]
        assert {operation for operation, _, _ in fake.calls} == {
            "role_suggestion",
            "concept_generation",
            "role_refinement",
        }


def test_invalid_ai_reference_repair_and_do_not_replace_manual_draft(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, members = initialize(lead)
        assert write_roles(lead, path, [assignment(members[0], req)]).status_code == 200
        assert start_launch(lead, path, case, "/working-roles/generate").status_code == 202
        fake = LaunchFake(
            {"assignments": [assignment({"id": str(uuid4())}, req)]},
            {"assignments": [assignment(members[0], req, primary="Backend specialist")]},
        )
        assert run(Worker.for_local_provider(app.state.hako_jobs, fake))
        assert [x[2] for x in fake.calls] == [None, "invalid_role_member"]
        proposal = lead.get(path + "/proposals").json()[0]
        denied = review(lead, path, proposal, version=1)
        assert denied.json()["error"]["code"] == "confirm_draft_replace"
        accepted = lead.post(
            path + "/proposals/" + proposal["id"] + "/accept",
            headers={"Idempotency-Key": "replace"},
            json={
                "expected_version": 1,
                "replace_draft": True,
            },
        )
        assert accepted.status_code == 200
        assert (
            lead.get(path + "/working-roles/versions/1").json()["data"]["assignments"][0]["primary"]
            == "Backend"
        )


@pytest.mark.parametrize("change", ["skills", "requirements", "transfer", "cancel", "select"])
def test_launch_worker_drops_stale_or_canceled_result(settings, change):
    app, _ = enabled(settings)
    entered, release = Event(), Event()

    class Held(LaunchFake):
        async def analyze_launch(self, operation, context, repair_code):
            entered.set()
            assert await asyncio.to_thread(release.wait, 6)
            return await super().analyze_launch(operation, context, repair_code)

    with browser(app) as lead, browser(app) as member:
        register(lead, "lead")
        register(member, "member")
        path, case, req, members = initialize(lead, member=member)
        endpoint = "/working-roles/generate"
        if change == "select":
            preliminary(lead, path, req, members)
            chosen = select(lead, path, req)
            endpoint = "/working-roles/refine"
        job = start_launch(lead, path, case, endpoint).json()
        fake = Held({"assignments": [assignment(m, req) for m in members]})
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(run, Worker.for_local_provider(app.state.hako_jobs, fake))
            try:
                assert entered.wait(6)
                if change == "skills":
                    assert (
                        save_skills(
                            member, path, version=1, preferred_directions=["UX"]
                        ).status_code
                        == 200
                    )
                elif change == "requirements":
                    assert (
                        draft(lead, path, case, [item(case, id=req)], 1, "Update").status_code
                        == 200
                    )
                    assert publish(lead, path, case, 2, key="reqs2").status_code == 200
                elif change == "transfer":
                    target = next(m for m in members if m["role"] == "member")
                    assert (
                        lead.post(
                            path + "/transfer-ownership", json={"member_id": target["id"]}
                        ).status_code
                        == 200
                    )
                elif change == "select":
                    other = chosen["data"]["declined_ids"][0]
                    assert (
                        decide(
                            lead,
                            path,
                            "/concepts/" + other + "/select",
                            chosen["version"],
                            "select2",
                        ).status_code
                        == 200
                    )
                else:
                    assert lead.post(path + "/jobs/" + job["id"] + "/cancel").status_code == 200
            finally:
                release.set()
            assert future.result()
        result = member.get(path + "/jobs/" + job["id"]).json()
        assert result["state"] == ("canceled" if change == "cancel" else "stale")
        assert result["proposal_id"] is None


def test_competing_role_drafts_and_legacy_coach_off(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, req, members = initialize(lead)
        barrier = Barrier(2)

        def save(label):
            barrier.wait(timeout=5)
            return write_roles(lead, path, [assignment(members[0], req, primary=label)])

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(r.status_code for r in pool.map(save, ("One", "Two"))) == [200, 409]
        disabled = lead.post(path + "/coach", json={"mode": "idea", "message": "Promote me"})
        assert disabled.status_code == 503
        assert lead.get(path + "/coach").json() == []
        assert lead.get(path + "/working-roles").json()["approved"] is None


def test_v8_migrates_nonempty_queue_and_rolls_back(settings, monkeypatch):
    db = Database(settings.database_path)
    with closing(db.connect()) as conn, conn:
        for ddl in (
            *SCHEMA,
            *IDENTITY_SCHEMA,
            *MEMBERSHIP_SCHEMA,
            *LOBBY_SCHEMA,
            *CASE_SCHEMA,
            *HAKO_SCHEMA,
        ):
            conn.execute(ddl)
        conn.execute("INSERT INTO projects VALUES ('p', ?)", ('{"name":"old"}',))
        conn.execute("INSERT INTO users VALUES ('u','user','User','mock')")
        conn.execute("""INSERT INTO case_versions VALUES
            ('c','p',1,'u','2026-12-10T00:00:00Z','manual',NULL,'hash',X'00','{}')""")
        conn.execute("""INSERT INTO ai_jobs(id,project_id,actor_id,case_version_id,operation,state,
            input,fingerprint,max_attempts,created_at,next_attempt_at)
            VALUES ('j','p','u','c','case_analysis','succeeded','{}','fp',1,0,0)""")
        conn.execute("INSERT INTO ai_job_requests VALUES ('p','k','c',0,'j')")
        conn.execute("""INSERT INTO ai_proposals(id,project_id,job_id,validation_status,notices,
            provenance,created_at) VALUES ('x','p','j','valid','[]','{}',0)""")
        conn.execute("""INSERT INTO ai_usage(id,job_id,attempt_token,purpose,
            reserved_at,total_tokens)
            VALUES ('budget','j','lease','generate',0,42)""")
        conn.execute("PRAGMA user_version=7")
    migrate = store.migrate_hako

    def broken(conn):
        migrate(conn)
        conn.execute("INVALID DDL")

    with monkeypatch.context() as patch:
        patch.setattr(store, "migrate_hako", broken)
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (7,)
        assert conn.execute("SELECT id FROM ai_jobs").fetchone() == ("j",)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='launch_versions'").fetchone()
            is None
        )
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (32,)
        assert conn.execute("SELECT id,operation FROM ai_jobs").fetchone() == ("j", "case_analysis")
        assert conn.execute("SELECT job_id,total_tokens FROM ai_usage").fetchone() == ("j", 42)
        assert conn.execute("SELECT job_id,applied_launch_id FROM ai_proposals").fetchone() == (
            "j",
            None,
        )
        assert conn.execute("SELECT job_id FROM ai_job_requests").fetchone() == ("j",)
        assert conn.execute("SELECT count(*) FROM launch_versions").fetchone() == (0,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_stale_saved_proposal_cannot_replace_roles(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, case, req, members = initialize(lead)
        assert start_launch(lead, path, case, "/working-roles/generate").status_code == 202
        assert run(
            Worker.for_local_provider(
                app.state.hako_jobs,
                LaunchFake(
                    {
                        "assignments": [assignment(members[0], req)],
                    }
                ),
            )
        )
        proposal = lead.get(path + "/proposals").json()[0]
        assert (
            write_roles(lead, path, [assignment(members[0], req, primary="Manual")]).status_code
            == 200
        )
        assert lead.get(path + "/proposals/" + proposal["id"]).json()["stale"]
        result = lead.post(
            path + "/proposals/" + proposal["id"] + "/accept",
            headers={"Idempotency-Key": "try-stale"},
            json={
                "expected_version": 1,
                "replace_draft": True,
            },
        )
        assert result.json()["error"]["code"] == "proposal_stale"
        assert (
            lead.get(path + "/working-roles").json()["draft"]["data"]["assignments"][0]["primary"]
            == "Manual"
        )


def test_foreign_requirement_and_incomplete_model_concepts(settings):
    app, _ = enabled(settings)
    with browser(app) as lead:
        register(lead, "lead")
        other, _, foreign, _ = initialize(lead, "Other")
        path, case, req, members = initialize(lead)
        preliminary(lead, path, req, members)
        assert (
            lead.put(
                path + "/concepts", json={"expected_version": 0, "concepts": [option(foreign)]}
            ).status_code
            == 422
        )
        assert start_launch(lead, path, case, "/concepts/generate").status_code == 202
        incomplete = option(
            req,
            coverage=[],
            mvp=[
                {
                    "name": "Screen",
                    "goal": "Simplify access",
                    "verification": "Open screen",
                }
            ],
        )
        fake = LaunchFake(
            {"concepts": [option(foreign), option(req)]},
            {"concepts": [incomplete, option(req, "Valid")]},
        )
        assert run(Worker.for_local_provider(app.state.hako_jobs, fake))
        current = first_job(lead, path)
        assert current["error_code"] == "ai_response_invalid"
        proposal = lead.get(path + "/proposals/" + current["proposal_id"]).json()
        assert proposal["notices"] == ["mandatory_uncovered"]
        assert lead.get(path + "/concepts").json()["draft"] is None
        assert lead.get(other + "/concepts").json()["draft"] is None
