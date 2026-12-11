"""Lifecycle, scoped authorization and v10 migration regressions."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from conftest import drop_sync_schema
from test_auth import COOKIE, browser, register
from test_lobby import INTERVAL, joined
from test_memberships import accept, invite
from test_memberships import approve as approve_membership
from test_planning import approve, content, create_app, save, setup, task

from backend.database import store
from backend.database.store import Database


def route(path, card):
    return path + "/plan/tasks/" + card["id"]


def decision(client, url, action, version, *, key=None, reason="Team decision"):
    return client.post(
        url + "/transitions",
        headers={"Idempotency-Key": key or f"{action}-{version}"},
        json={"action": action, "expected_version": version, "reason": reason},
    )


def add(client, url, version, text, *, key=None, related=None):
    data = {"expected_version": version, "kind": "technical", "description": text}
    if related:
        data["related_task_id"] = related
    return client.post(
        url + "/blockers",
        headers={"Idempotency-Key": key or f"block-{version}"},
        json=data,
    )


def resolve(client, url, blocker_id, version):
    return client.post(
        url + f"/blockers/{blocker_id}/resolve",
        headers={"Idempotency-Key": f"resolve-{version}"},
        json={"expected_version": version, "reason": "Obstacle cleared"},
    )


def materialize(lead, *, member=None, mentor=None, change=None):
    path, _, req, owner, passport = setup(
        lead,
        member=member,
        mentor=mentor,
        member_availability=[INTERVAL],
    )
    plan = content(owner, req)
    if change:
        change(path, req, owner, plan)
    save(lead, path, passport, plan).raise_for_status()
    approved = approve(lead, path)
    approved.raise_for_status()
    return path, approved.json(), lead.get(path + "/plan").json()["tasks"]


def test_successful_lifecycle_preserves_plan_and_history(settings):
    app = create_app(settings)
    with browser(app) as lead:
        user = register(lead, "lead").json()
        path, approved, (root, child) = materialize(lead)
        url = route(path, root)
        assert not lead.get(route(path, child)).json()["actions"]["start"]["allowed"]
        assert (
            decision(lead, url, "defer", 1, reason=None).json()["error"]["code"]
            == "task_reason_required"
        )
        first = lead.post(
            url + "/start",
            headers={"Idempotency-Key": "start-shared"},
            json={"expected_version": 1},
        )
        first.raise_for_status()
        assert (
            decision(lead, url, "start", 1, key="start-shared", reason=None).json() == first.json()
        )
        assert decision(lead, url, "start", 2).json()["error"]["code"] == "invalid_transition"
        assert decision(lead, url, "defer", 1).json()["error"]["code"] == "version_conflict"
        deferred = decision(lead, url, "defer", 2).json()
        assert deferred["status"] == "deferred" and deferred["version"] == 3
        assert decision(lead, url, "start", 3).json()["error"]["code"] == "invalid_transition"
        assert decision(lead, url, "cancel", 3).json()["status"] == "canceled"
        assert decision(lead, url, "restore", 4).json()["status"] == "deferred"
        resumed = decision(lead, url, "restore", 5).json()
        assert resumed["status"] == "in_progress" and resumed["version"] == 6
        history = lead.get(url + "/history", params={"limit": 1, "offset": 1}).json()
        assert history[0]["previous_status"] == "canceled"
        assert history[0]["new_status"] == "deferred"
        assert history[0]["actor_id"] == user["id"] and history[0]["reason"] == "Team decision"
        assert history[0]["links"] == [{"kind": "dependent_task", "id": child["id"]}]
        assert lead.get(path + "/plan").json()["approved"] == approved


def test_two_manual_blockers_resolve_independently_and_cannot_clear_server_dependency(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, (root, child) = materialize(lead)
        url = route(path, root)
        assert decision(lead, url, "start", 1).status_code == 200
        first = add(lead, url, 2, "Network unavailable", related=child["id"])
        first.raise_for_status()
        assert add(lead, url, 2, "Network unavailable", related=child["id"]).json() == first.json()
        blocker = first.json()["execution"]["blockers"][0]
        assert blocker["related_task_id"] == child["id"]
        assert first.json()["status"] == "blocked"
        assert first.json()["execution"]["previous_work_status"] == "in_progress"
        second = add(lead, url, 3, "Missing input").json()
        other = next(b for b in second["execution"]["blockers"] if b["id"] != blocker["id"])
        retained = resolve(lead, url, blocker["id"], 4).json()
        assert retained["status"] == "blocked"
        assert [b["id"] for b in retained["execution"]["blockers"]] == [other["id"]]
        resumed = resolve(lead, url, other["id"], 5).json()
        assert resumed["status"] == "in_progress"
        stored = {b["id"]: b for b in lead.get(url + "/blockers").json()}[blocker["id"]]
        assert stored["state"] == "resolved" and stored["resolution"] == "Obstacle cleared"
        assert (
            stored["author_id"]
            and stored["created_at"]
            and stored["resolved_by"]
            and stored["resolved_at"]
        )
        dependent = route(path, child)
        server = lead.get(dependent + "/blockers").json()[0]
        assert server["source"] == "server" and server["related_task_id"] == root["id"]
        denied = resolve(lead, dependent, server["id"], 1)
        assert denied.json()["error"]["code"] == "blocker_server_managed"
        assert resolve(lead, dependent, blocker["id"], 1).status_code == 404
        assert (
            decision(lead, dependent, "start", 1, key="dependent-start").json()["error"]["code"]
            == "unmet_dependencies"
        )


@pytest.mark.parametrize("action,status", [("defer", "deferred"), ("cancel", "canceled")])
def test_suspended_prerequisite_still_blocks_and_exposes_transitive_scope(settings, action, status):
    def extend(path, req, owner, plan):
        plan["tasks"].append(task("C", owner, req, 50, 60, depends_on=["B"]))
        plan["tasks"].append(task("Independent", owner, req, 110, 120))

    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, (root, child, grandchild, independent) = materialize(lead, change=extend)
        suspended = decision(lead, route(path, root), action, 1)
        suspended.raise_for_status()
        card = suspended.json()
        assert card["status"] == status
        assert set(card["execution"]["downstream_task_ids"]) == {child["id"], grandchild["id"]}
        blocker = lead.get(route(path, child) + "/blockers").json()[0]
        assert blocker["prerequisite_status"] == status
        assert (
            decision(lead, route(path, child), "start", 1).json()["error"]["code"]
            == "unmet_dependencies"
        )
        assert decision(lead, route(path, independent), "start", 1).status_code == 200


@pytest.mark.parametrize("action", ["complete", "submit_for_review", "request_changes", "reopen"])
def test_review_commands_require_valid_status_and_legacy_cannot_set_done(settings, action):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        url = route(path, root)
        assert decision(lead, url, action, 1).json()["error"]["code"] == "invalid_transition"
        assert decision(lead, url, "done", 1).status_code == 422
        old_url = path + "/tasks/" + root["id"]
        assert (
            lead.patch(old_url, json={"status": "done"}).json()["error"]["code"]
            == "plan_task_protected"
        )
        assert lead.delete(old_url).json()["error"]["code"] == "plan_task_protected"
        assert (
            lead.put(
                old_url + "/assignment",
                json={"expected_version": 1, "assignee_membership_id": None},
            ).json()["error"]["code"]
            == "plan_task_protected"
        )
        assert lead.get(url).json()["version"] == 1


def test_membership_authorization_collaboration_and_departure(settings):
    app = create_app(settings)
    with (
        browser(app) as lead,
        browser(app) as owner,
        browser(app) as assistant,
        browser(app) as mentor,
    ):
        register(lead, "lead")
        owner_user = register(owner, "owner").json()
        extra_user = register(assistant, "assistant").json()
        mentor_user = register(mentor, "mentor").json()
        path, _, req, lead_id, passport = setup(
            lead,
            member=owner,
            member_availability=[INTERVAL],
            mentor=mentor,
        )
        # The second existing executor is the lead. The extra user joins only after approval.
        roster = {m["user_id"]: m["id"] for m in lead.get(path + "/members").json()}
        owner_id = roster[owner_user["id"]]
        mentor_id = roster[mentor_user["id"]]
        plan = content(lead_id, req)
        plan["tasks"][0]["assignee_membership_id"] = owner_id
        plan["tasks"][0]["additional_assignee_membership_ids"] = [lead_id]
        plan["tasks"][0]["reviewer_membership_id"] = mentor_id
        plan["tasks"][0]["confirmation_policy"] = "reviewer"
        written = save(lead, path, passport, plan)
        written.raise_for_status()
        workloads = written.json()["validation"]["workload"]
        assert sum(item["estimated_minutes"] for item in workloads) == 50
        approved = approve(lead, path)
        approved.raise_for_status()
        root, other = lead.get(path + "/plan").json()["tasks"]
        url = route(path, root)
        assert root["additional_assignee_membership_ids"] == [lead_id]
        assert {card["id"] for card in lead.get(path + "/tasks/me").json()} == {
            root["id"],
            other["id"],
        }
        assert owner.get(path + "/tasks/me").json()[0]["id"] == root["id"]
        assert owner.get(url).json()["actions"]["start"]["allowed"]
        assert not owner.get(url).json()["actions"]["defer"]["allowed"]
        assert mentor.get(url).status_code == 200
        assert mentor.get(path + "/tasks/me").status_code == 403
        assert decision(mentor, url, "start", 1).status_code == 403
        assert decision(mentor, url, "complete", 1).json()["error"]["code"] == "invalid_transition"
        assert add(mentor, url, 1, "Not an executor").status_code == 403
        joined(lead, assistant, path)
        assert assistant.get(url).status_code == 200
        assert assistant.get(path + "/tasks/me").json() == []
        assert decision(assistant, url, "start", 1).status_code == 403
        assert extra_user["id"] != owner_user["id"]
        assert decision(owner, route(path, other), "start", 1).status_code == 403
        assert decision(owner, url, "start", 1).status_code == 200
        assert decision(owner, url, "defer", 2).status_code == 403
        assert owner.post(path + "/leave").status_code == 204
        assert owner.get(url).status_code == 404
        after = lead.get(url).json()
        assert after["needs_assignment"] and after["assignee_membership_id"] is None
        assert after["execution"]["work_status"] == "in_progress" and after["status"] == "blocked"
        assert after["history"][-1]["kind"] == "assignment_ended" and after["version"] == 3
        renewed = accept(owner, invite(lead, path)).json()
        assert renewed["id"] == owner_id
        approve_membership(lead, path, renewed).raise_for_status()
        assert owner.get(path + "/tasks/me").json() == []
        assert decision(owner, url, "start", 3).status_code == 403


def test_additional_member_actions_end_without_restoring_on_rejoin(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as extra:
        register(lead, "lead")
        user = register(extra, "extra").json()
        ids = []

        def configure(path, req, owner, plan):
            ids.append(
                next(
                    m["id"]
                    for m in lead.get(path + "/members").json()
                    if m["user_id"] == user["id"]
                )
            )
            plan["tasks"][0]["additional_assignee_membership_ids"] = ids.copy()

        path, _, (root, _) = materialize(lead, member=extra, change=configure)
        url = route(path, root)
        assert extra.get(path + "/tasks/me").json()[0]["id"] == root["id"]
        assert extra.post(url + "/start", json={"expected_version": 1}).status_code == 200
        manual = add(extra, url, 2, "External problem").json()["execution"]["blockers"][0]
        assert extra.post(path + "/leave").status_code == 204
        after = lead.get(url).json()
        assert after["additional_assignee_membership_ids"] == [] and not after["needs_assignment"]
        assert after["ended_additional_assignee_membership_ids"] == [ids[0]]
        assert after["version"] == 4 and after["status"] == "blocked"
        assert after["history"][-1]["links"] == [{"kind": "membership", "id": ids[0]}]
        renewed = accept(extra, invite(lead, path)).json()
        approve_membership(lead, path, renewed).raise_for_status()
        assert renewed["id"] == ids[0] and extra.get(path + "/tasks/me").json() == []
        assert resolve(extra, url, manual["id"], 4).status_code == 403
        assert resolve(lead, url, manual["id"], 4).json()["status"] == "in_progress"


def test_rejects_duplicate_mentor_and_foreign_additional_assignments(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as mentor, browser(app) as foreign:
        register(lead, "lead")
        register(mentor, "mentor")
        foreign_user = register(foreign, "foreign").json()
        foreign_project, _, _, _, _ = setup(foreign)
        foreign_id = next(
            m["id"]
            for m in foreign.get(foreign_project + "/members").json()
            if m["user_id"] == foreign_user["id"]
        )
        path, _, req, owner, passport = setup(lead, mentor=mentor)
        mentor_id = next(
            m["id"] for m in lead.get(path + "/members").json() if m["role"] == "mentor"
        )
        plan = content(owner, req)
        plan["tasks"][0]["additional_assignee_membership_ids"] = [owner, mentor_id, foreign_id]
        invalid = save(lead, path, passport, plan).json()["validation"]["errors"]
        assert {e["code"] for e in invalid} >= {"duplicate_assignee", "invalid_additional_assignee"}
        assert approve(lead, path).status_code == 409


def test_project_isolation_for_working_tasks_and_manual_related_task(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        foreign, _, (other, _) = materialize(lead)
        url = route(path, root)
        assert lead.get(route(path, other)).status_code == 404
        assert decision(lead, route(path, other), "start", 1).status_code == 404
        assert (
            add(lead, url, 1, "Foreign link", related=other["id"]).json()["error"]["code"]
            == "invalid_related_task"
        )
        blocker = add(lead, route(foreign, other), 1, "Foreign").json()["execution"]["blockers"][0]
        assert resolve(lead, url, blocker["id"], 1).status_code == 404


def test_concurrent_commands_have_one_winner_and_one_history_event(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, child) = materialize(lead)
        url = route(path, root)
        cookie = lead.cookies[COOKIE]
        barrier = Barrier(2)

        def compete(action):
            with browser(app, cookies={COOKIE: cookie}) as client:
                barrier.wait(timeout=5)
                return decision(client, url, action, 1, key=action)

        with ThreadPoolExecutor(max_workers=2) as pool:
            reactions = list(pool.map(compete, ["defer", "cancel"]))
        assert sorted(response.status_code for response in reactions) == [200, 409]
        winner = next(response for response in reactions if response.status_code == 200)
        action = "cancel" if winner.json()["status"] == "canceled" else "defer"
        assert decision(lead, url, action, 1, key=action).json() == winner.json()
        assert decision(lead, url, action, 1, key=action, reason="Other").status_code == 409
        assert decision(lead, route(path, child), action, 1, key=action).status_code == 409
        assert len(lead.get(url + "/history").json()) == 2


def test_version_and_manual_blocker_rollback_on_event_failure(settings):
    with browser(create_app(settings)) as lead:
        register(lead, "lead")
        path, _, (root, child) = materialize(lead)
        url = route(path, root)
        db = Database(settings.database_path)
        with db.transaction(write=True) as repo:
            repo.connection.execute(
                """CREATE TRIGGER reject_blocker_event BEFORE INSERT ON membership_events
                   WHEN NEW.kind='plan_task_blocker_added'
                   BEGIN SELECT RAISE(ABORT, 'audit failure'); END"""
            )
        assert add(lead, url, 1, "Retry", related=child["id"]).status_code == 409
        assert lead.get(url).json()["version"] == 1
        assert lead.get(url + "/blockers").json() == []
        assert len(lead.get(url + "/history").json()) == 1
        with db.transaction(write=True) as repo:
            assert (
                repo.connection.execute("SELECT COUNT(*) FROM task_execution_requests").fetchone()[
                    0
                ]
                == 0
            )
            repo.connection.execute("DROP TRIGGER reject_blocker_event")
        add(lead, url, 1, "Retry", related=child["id"]).raise_for_status()
        assert lead.delete(path).status_code == 204


def test_rechecks_role_between_http_and_transaction(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        old = register(lead, "lead").json()
        new = register(member, "member").json()
        path, _, (root, _) = materialize(lead, member=member)
        successor = next(
            m["id"] for m in lead.get(path + "/members").json() if m["user_id"] == new["id"]
        )
        original = app.state.auth.project_role

        def transfer_after_check(user, project):
            role = original(user, project)
            if role == "teamlead" and user == old["id"]:
                app.state.memberships.transfer(project, user, successor)
            return role

        monkeypatch.setattr(app.state.auth, "project_role", transfer_after_check)
        assert decision(lead, route(path, root), "defer", 1).status_code == 403
        assert member.get(route(path, root)).json()["version"] == 1


def test_v9_migration_rollback_restart_preserves_plan_and_records(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "lead")
        path, approved, (root, _) = materialize(lead)
        cookie = lead.cookies[COOKIE]
    db = Database(settings.database_path)
    with db.transaction(write=True) as repo:
        drop_sync_schema(repo.connection)
        for table in ("task_blockers", "task_execution_requests", "task_collaborators"):
            repo.connection.execute(f"DROP TABLE {table}")
        repo.connection.execute("PRAGMA user_version=9")
    with monkeypatch.context() as patch:
        patch.setattr(store, "EXECUTION_SCHEMA", (*store.EXECUTION_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with db.transaction() as repo:
        assert repo.connection.execute("PRAGMA user_version").fetchone() == (9,)
        assert not repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE name='task_blockers'"
        ).fetchone()
        assert repo.get("tasks", root["id"])["version"] == 1
    db.initialize()
    db.initialize()
    with browser(create_app(settings), cookies={COOKIE: cookie}) as lead:
        assert lead.get(path + "/plan").json()["approved"] == approved
        assert decision(lead, route(path, root), "start", 1).status_code == 200
        block = add(lead, route(path, root), 2, "Persistent blocker")
        block.raise_for_status()
    with browser(create_app(settings), cookies={COOKIE: cookie}) as lead:
        assert lead.get(route(path, root)).json()["status"] == "blocked"
        assert len(lead.get(route(path, root) + "/history").json()) == 3
        with db.transaction() as repo:
            assert repo.connection.execute("PRAGMA user_version").fetchone() == (20,)
            assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_restore_keeps_manual_blocker_and_works_with_hako_disabled(settings):
    app = create_app(replace(settings, ai_disabled=True))
    with browser(app) as lead:
        register(lead, "lead")
        path, _, (root, _) = materialize(lead)
        url = route(path, root)
        manual = add(lead, url, 1, "Awaiting input").json()["execution"]["blockers"][0]
        deferred = decision(lead, url, "defer", 2).json()
        assert deferred["execution"]["restore_to_work_status"] == "todo"
        assert deferred["execution"]["status_reason"] == "Team decision"
        restored = decision(lead, url, "restore", 3).json()
        assert restored["status"] == "blocked"
        assert restored["execution"]["previous_work_status"] == "todo"
        assert decision(lead, url, "start", 4).json()["error"]["code"] == "task_blocked"
        assert resolve(lead, url, manual["id"], 4).json()["status"] == "todo"
        assert decision(lead, url, "start", 5).status_code == 200
        for address in (url, url + "/history", url + "/blockers", path + "/plan"):
            payload = json.dumps(lead.get(address).json())
            assert all(
                item not in payload for item in ("PRIVATE", "LEAD ONLY", "private_constraints")
            )
