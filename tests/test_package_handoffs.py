"""Source-specific transfer, explicit delta and fresh delivery ACL for §15.9/43.7."""

import sqlite3
from contextlib import ExitStack
from time import time

import pytest
from test_auth import browser, register
from test_execution import add, decision, materialize, route
from test_governance import command
from test_hako_proactive import notices
from test_planning import create_app, minute
from test_results import move, reviewer_plan, verdict
from test_sync import feed, snapshot
from test_technical import approve, create_technical_context, draft, item, publish
from test_verification import prepare, require

from backend.account_lifecycle import cleanup_transient_data
from backend.api.hako_packages import _scope
from backend.database import store
from backend.services import hako_work_package, sync_feed


def synthetic(stack, settings, origin="Backend", target="Frontend"):
    app = create_app(settings)
    lead, other, mentor = [stack.enter_context(browser(app)) for _ in range(3)]
    register(lead, "lead")
    person = register(other, "reader").json()["id"]
    register(mentor, "observer")

    def select(path, req, owner, plan):
        reviewer_plan(lead, person)(path, req, owner, plan)
        src, dest = plan["tasks"]
        src.update(direction=origin)
        dest.update(
            direction=target,
            assignee_membership_id=src["reviewer_membership_id"],
            integration=True,
            priority="critical",
            confirmation_policy="reviewer",
            reviewer_membership_id=owner,
        )
        plan["milestones"][0]["requires_integration_evidence"] = True

    path, _, (source, recipient) = materialize(lead, member=other, mentor=mentor, change=select)
    return app, path, source, recipient, lead, other, mentor


def incoming(client, path):
    items = require(client.get(path + "/work-packages/offers"), 200)
    return [r["handoff"] for r in items if r["kind"] == "integration"]


def confirm(lead, other, path, source):
    url, result, criterion, material = prepare(lead, path, source)
    require(verdict(other, result, 5, criterion, evidence=[material]), 201)
    require(move(other, url, "complete", 6, result), 200)
    return result.split("/")[-1]


def download(client, path, receipt, status=200):
    url = path + "/work-packages/" + receipt["package_id"] + "/download"
    return require(client.get(url, params={"version": receipt["version"]}), status)


def handoff(client, path, offer, key="receive", status=200):
    return require(
        command(
            client,
            path + "/work-packages",
            key,
            kind="integration",
            task_id=offer["task_id"],
            handoff=offer,
        ),
        status,
    )


@pytest.mark.parametrize(
    "origin,target,transfer",
    [
        ("Backend", "Frontend", "backend_frontend"),
        ("Дизайн", "Frontend", "design_frontend"),
        ("Аналитика", "Разработка", "analysis_development"),
        ("Разработка", "QA", "development_qa"),
        ("AI", "Backend", "ai_backend"),
        ("Backend", "Presentation", "team_presentation"),
    ],
)
def test_six_actual_role_handoffs_are_lazy_addressed_and_versioned(
    settings, origin, target, transfer
):
    with ExitStack() as stack:
        app, path, source, dest, lead, other, mentor = synthetic(stack, settings, origin, target)
        project = path.split("/")[-1]
        assert not incoming(other, path) and not incoming(mentor, path)
        assert any(
            p["kind"] == "starter" for p in require(other.get(path + "/work-packages/offers"), 200)
        )
        assert not notices(other, project, {"handoff_offer"})
        if transfer != "team_presentation":
            _, producer, consumer, contract, data, artifacts = create_technical_context(
                lead, path, dest["assignee_membership_id"], source["assignee_membership_id"], dest
            )
            scenario = publish(
                lead,
                path,
                "scenario",
                item(
                    "scenario",
                    "Shared input",
                    purpose="main_flow",
                    owner_id=dest["assignee_membership_id"],
                    milestone_id=dest["milestone_id"],
                    task_ids=[dest["id"]],
                    component_revisions=[producer["id"], consumer["id"]],
                    contract_revisions=[contract["id"]],
                    artifact_revisions=[r["id"] for r in artifacts],
                    steps=["Check the current contract"],
                    success_criteria=["Shared material is current"],
                    expected_result="Consumer reads the approved input",
                    deadline=minute(55),
                ),
            )
        result = confirm(lead, other, path, source)
        if transfer == "team_presentation":
            assert not incoming(other, path)
            assert require(other.get(path + "/defense/participation"), 200)["willing"] is None
            require(
                other.put(
                    path + "/defense/participation", json={"expected_version": 0, "willing": True}
                ),
                200,
            )
        (offered,) = incoming(other, path)
        assert offered["transition"] == transfer and offered["from_task_id"] == source["id"]
        assert offered["to_member_id"] == dest["assignee_membership_id"]
        assert not incoming(lead, path) and not incoming(mentor, path)
        assert len(notices(other, project, {"handoff_offer"})) == 1
        with app.state.auth.database.transaction() as repo:
            assert repo.connection.execute("SELECT COUNT(*) FROM package_receipts").fetchone() == (
                0,
            )
        handoff(mentor, path, offered, status=404)
        handoff(lead, path, offered, status=404)
        handoff(other, path, offered | {"basis": "0" * 64}, status=409)
        receipt = handoff(other, path, offered)
        assert handoff(other, path, offered) == receipt
        assert download(other, path, receipt) == receipt
        download(lead, path, receipt, 404)
        download(mentor, path, receipt, 404)
        data = receipt["manifest"]
        assert (
            data["context_mode"] == "full"
            and data["transfer_policy"]["external_access_granted"] is False
        )
        assert data["sender_id"] == offered["from_member_id"]
        assert data["recipient_id"] == offered["to_member_id"]
        assert data["handoff"]["proof"]["result_id"] == result
        assert data["sources"]["from_result_id"] == result
        assert data["sources"]["from_task_id"] == source["id"]
        assert data["responsibility"]["primary"]
        assert data["handoff"]["proof"]["confirmed_criteria"]
        assert data["handoff"]["integration_verified"] is None
        assert (
            data["concept"]["idea"]
            and data["task"]["verification_method"]
            and data["report_fields"]
        )
        assert data["handoff"]["objective"]
        require(
            move(lead, route(path, source), "reopen", 7, result, reason="Verify the revised input"),
            200,
        )
        download(other, path, receipt, 409)
        assert not incoming(other, path)
        assert not notices(other, project, {"handoff_offer"})
        assert len(notices(other, project, {"package_outdated"})) == 1
        assert not notices(mentor, project, {"handoff_offer", "package_outdated"})
        if transfer == "team_presentation":
            require(
                other.put(
                    path + "/defense/participation", json={"expected_version": 1, "willing": False}
                ),
                200,
            )
            assert not incoming(other, path)
            assert not notices(other, project, {"package_outdated"})
            assert require(other.get(path + "/work-packages"), 200) == []
            download(other, path, receipt, 409)
        else:
            assert contract["id"] in data["sources"]["technical_revision_ids"]
            assert scenario["id"] in data["sources"]["technical_revision_ids"]
            assert data["integration"][0]["http"]["path"] == "/value"
            assert any(r["kind"] == "scenario" for r in data["technical"])
        assert "skill" not in data and "private" not in data


def test_confirmed_previous_context_yields_only_delta_and_fresh_ttl_and_revocation(settings):
    with ExitStack() as stack:
        app, path, task, other, client, member, _ = synthetic(stack, settings)
        url = path + "/work-packages"
        path_task = route(path, task)
        args = {"kind": "continuation", "task_id": task["id"]}
        require(decision(client, path_task, "start", 1), 200)
        first = require(command(client, url, "first", **args, tool="Codex"), 200)
        assert first == require(command(client, url, "first", **args, tool="Codex"), 200)
        assert command(client, url, "first", **args, tool="Cursor").status_code == 409
        receipt = first["package_id"]
        require(add(client, path_task, 2, "Waiting on the approved response"), 200)
        download(client, path, first, 409)
        assert len(notices(client, path.split("/")[-1], {"package_outdated"})) == 1
        choice = {"previous_package_id": receipt, "tool": "Cursor"}
        full = require(command(client, url, "full", **args, **choice), 200)
        assert full["manifest"]["context_mode"] == "full" and "concept" in full["manifest"]
        incremental = require(
            command(client, url, "changed", **args, **choice, previous_context_confirmed=True), 200
        )
        changed = incremental["manifest"]
        assert changed["context_mode"] == "delta"
        assert "task" not in changed and "task" in changed["unchanged_sections"]
        assert "concept" not in changed and "concept" in changed["unchanged_sections"]
        assert changed["continuation"]["blockers"] and changed["target"] == "cursor"
        assert incremental["expires_at"] <= first["expires_at"]
        assert download(client, path, incremental) == incremental
        # Older clients omit the optional key. The same receipt must survive a reconnect.
        unkeyed = args | choice | {"previous_context_confirmed": True}
        restored = require(client.post(url, json=unkeyed), 200)
        assert restored["manifest"] == incremental["manifest"]
        assert require(client.post(url, json=unkeyed), 200) == restored
        foreign = command(
            member,
            url,
            "different-owner",
            task_id=other["id"],
            **choice,
            previous_context_confirmed=True,
        )
        assert foreign.status_code == 404
        assert client.delete(url + "/" + receipt).status_code == 204
        assert [r["package_id"] for r in require(client.get(url), 200)] == [full["package_id"]]
        download(client, path, restored, 404)
        download(client, path, incremental, 404)
        assert download(client, path, full) == full
        db = app.state.auth.database
        with db.transaction() as repo:
            assert "Waiting on the approved response" not in str(
                repo.connection.execute("SELECT * FROM package_receipts").fetchall()
            )
        cleanup_transient_data(db, int(time()) + 86401)
        with db.transaction() as repo:
            assert not repo.connection.execute("SELECT 1 FROM package_receipts").fetchone()


def test_superseded_revision_withdraws_only_the_affected_delivery(settings):
    with ExitStack() as stack:
        _, path, src, dest, lead, member, _ = synthetic(stack, settings)
        _, _, _, contract, body, _ = create_technical_context(
            lead, path, dest["assignee_membership_id"], src["assignee_membership_id"], dest
        )
        confirm(lead, member, path, src)
        (offered,) = incoming(member, path)
        target = handoff(member, path, offered)
        other = require(lead.post(path + "/work-packages", json={"task_id": src["id"]}), 200)
        receipts = path + "/work-packages"
        before = snapshot(member, path)
        team_cursor = snapshot(lead, path)["cursor"]
        (current,) = require(member.get(receipts), 200)
        assert current["package_id"] == target["package_id"] and current["status"] == "ready"
        assert current["version"] == target["version"]
        revised = require(
            draft(
                lead,
                path,
                "new",
                body | {"inputs": ["New expected input"]},
                resource=contract["resource_id"],
                version=contract["version"],
            ),
            201,
        )
        accepted = require(approve(lead, path, revised, "updated"), 200)
        stream = feed(member, path, before["cursor"])
        (signal,) = [e for e in stream["events"] if e["kind"] == "work_packages_changed"]
        assert signal["visibility"] == "personal" and signal["object_id"] is None
        assert target["package_id"] not in str(stream)
        assert "work_packages_changed" not in str(feed(lead, path, team_cursor))
        now = snapshot(member, path)
        assert not feed(member, path, now["cursor"])["events"]
        response = member.get(receipts)
        assert "no-store" in response.headers["cache-control"]
        (outdated,) = require(response, 200)
        assert outdated == current | {
            "status": "stale",
            "version": None,
            "allowed_actions": ["revoke"],
        }
        assert "manifest" not in outdated and "source_refs" not in outdated
        (unrelated,) = require(lead.get(receipts), 200)
        assert unrelated["package_id"] == other["package_id"] and unrelated["status"] == "ready"
        download(member, path, target, 409)
        assert download(lead, path, other) == other
        handoff(member, path, offered, key="stale", status=409)
        fresh = handoff(member, path, incoming(member, path)[0], key="current")
        assert accepted["id"] in fresh["source_refs"]["technical_revision_ids"]
        assert download(member, path, fresh) == fresh
        assert (
            require(member.get(receipts, params={"limit": 1}), 200)[0]["package_id"]
            == fresh["package_id"]
        )
        assert require(member.get(receipts, params={"offset": 1}), 200) == [outdated]


def test_tool_exhaustion_preserves_actual_progress_and_manual_or_new_agent_path(settings):
    with ExitStack() as stack:
        _, path, task, _, lead, other, _ = synthetic(stack, settings)
        url = path + "/work-packages"
        args = {"kind": "continuation", "task_id": task["id"]}
        require(decision(lead, route(path, task), "start", 1), 200)
        saved = require(command(lead, url, "before", **args), 200)
        statement = require(
            command(
                lead,
                url + "/" + saved["package_id"] + "/reports",
                "observed",
                expected_version=saved["version"],
                summary="Only the request reader is implemented",
            ),
            201,
        )
        first = require(command(lead, url, "agent", **args, tool="codex"), 200)
        assert first["manifest"]["use"]["category"] == "coding"
        assert first["manifest"]["continuation"]["progress"]["source_id"] == statement["id"]
        tool = path + "/skills/me/tools/codex"
        require(
            lead.put(
                tool, json={"expected_version": 0, "availability": "exhausted", "access": "free"}
            ),
            200,
        )
        download(lead, path, first, 409)
        require(command(lead, url, "denied", **args, tool="codex"), 409)
        for new_tool in (None, "Claude", "Cursor"):
            full = require(
                command(
                    lead,
                    url,
                    "next-" + str(new_tool),
                    **args,
                    tool=new_tool,
                    previous_package_id=first["package_id"],
                ),
                200,
            )
            body = full["manifest"]
            assert body["context_mode"] == "full"
            assert body["continuation"]["progress"]["basis"] == "participant_report"
            assert body["continuation"]["progress"]["source_id"] == statement["id"]
            assert (
                body["use"]["category"]
                == {None: "manual", "Claude": "chat", "Cursor": "coding"}[new_tool]
            )
            assert "exhausted" not in str(body)
            download(other, path, full, 404)
        require(
            lead.put(
                tool, json={"expected_version": 1, "availability": "available", "access": "free"}
            ),
            200,
        )
        download(lead, path, first, 409)
        assert require(lead.get(route(path, task)), 200)["status"] == "in_progress"


def test_reentry_does_not_restore_previous_handoff_or_receipt(settings):
    from test_lobby import joined

    with ExitStack() as stack:
        _, path, src, dest, lead, member, _ = synthetic(stack, settings)
        create_technical_context(
            lead, path, dest["assignee_membership_id"], src["assignee_membership_id"], dest
        )
        confirm(lead, member, path, src)
        (offered,) = incoming(member, path)
        package = handoff(member, path, offered)
        assert member.post(path + "/leave").status_code == 204
        download(member, path, package, 404)
        joined(lead, member, path)
        download(member, path, package, 404)
        assert offered not in incoming(member, path)
        assert require(member.get(path + "/work-packages"), 200) == []
        assert not notices(member, path.split("/")[-1], {"handoff_offer", "package_outdated"})


def test_v39_rollback_preserves_existing_plan_and_scoped_legacy_package(settings, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(store, "SCHEMA_VERSION", 38)
        app = create_app(settings)
        db = app.state.auth.database
        with browser(app) as lead:
            actor = register(lead, "legacy").json()["id"]
            path, approved, (task, _) = materialize(lead)
            project = path.split("/")[-1]
            with db.transaction() as repo:
                c = repo.connection
                basis, content = hako_work_package._project_package(
                    c, project, actor, task["id"], None, "task", legacy=True
                )
                token = sync_feed.encode_cursor(c, "task-package", [basis])
                old = sync_feed.encode_cursor(
                    c,
                    "private-task-package",
                    [
                        project,
                        task["id"],
                        None,
                        int(time()) + 3600,
                        token,
                        _scope(c, project, actor),
                        "task",
                    ],
                )
            session = lead.cookies
    with monkeypatch.context() as failure:
        failure.setattr(store, "DELIVERY_SCHEMA", (*store.DELIVERY_SCHEMA, "INVALID SQL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone() == (38,)
        assert not c.execute(
            "SELECT 1 FROM sqlite_schema WHERE name IN ('package_receipts','presentation_choice')"
        ).fetchall()
        row = c.execute("SELECT plan_id FROM plan_tasks WHERE task_id=?", (task["id"],)).fetchone()
        assert row == (approved["id"],)
    db.initialize()
    db.initialize()
    with browser(create_app(settings)) as restored:
        restored.cookies.update(session)
        issued = require(restored.get(path + "/work-packages/" + old), 200)
        assert issued["manifest"] == content
    with db.transaction() as repo:
        c = repo.connection
        assert c.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        assert c.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert not c.execute("PRAGMA foreign_key_check").fetchall()
