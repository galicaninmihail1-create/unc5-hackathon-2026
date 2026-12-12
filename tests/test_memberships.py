import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from threading import Barrier

import pytest
from test_auth import ROOT, browser, register

from backend.api.auth import COOKIE
from backend.database import store
from backend.database.identity import IDENTITY_SCHEMA
from backend.database.store import SCHEMA, Database
from backend.main import create_app


def invite(client, path, role="member", **options):
    r = client.post(path + "/invitations", json={"role": role, **options})
    assert r.status_code == 201, r.text
    return r.json()


def accept(client, invitation, **extra):
    return client.post(ROOT + "/invitations/accept", json={"token": invitation["token"], **extra})


def create(client, name="Team"):
    response = client.post(ROOT + "/projects", json={"name": name})
    assert response.status_code == 201
    return ROOT + "/projects/" + response.json()["id"]


def approve(client, path, member):
    return client.patch(path + "/members/" + member["id"], json={"action": "approve"})


@pytest.mark.parametrize("role", ["member", "mentor"])
def test_accept_and_approve_without_role_escalation(settings, role):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as newcomer:
        register(lead, "lead")
        register(newcomer, "guest")
        path = create(lead)
        assert lead.post(path + "/invitations", json={"role": "teamlead"}).status_code == 422
        link = invite(lead, path, role)
        assert accept(newcomer, link, role="teamlead").status_code == 422
        pending = accept(newcomer, link)
        assert pending.status_code == 200
        member = pending.json()
        assert (member["role"], member["state"]) == (role, "pending")
        assert accept(newcomer, link).json() == member
        assert newcomer.get(ROOT + "/projects").json() == []
        assert newcomer.get(path + "/tasks").status_code == 404
        assert newcomer.get(path + "/members").status_code == 404
        assert approve(lead, path, member).json()["state"] == "active"
        assert newcomer.get(path + "/tasks").status_code == 200
        assert newcomer.get(path + "/coach").status_code == (200 if role == "member" else 403)
        assert newcomer.post(path + "/invitations", json={"role": "member"}).status_code == 403
        assert newcomer.get(path + "/invitations").status_code == 403
        assert newcomer.post(path + "/tasks", json={"title": "Blocked"}).status_code == 403
        assert (
            lead.patch(
                path + "/members/" + member["id"], json={"action": "approve", "role": "teamlead"}
            ).status_code
            == 422
        )
        different = invite(lead, path, "mentor" if role == "member" else "member")
        assert accept(newcomer, different).json()["role"] == role
        assert {i["id"]: i["uses"] for i in lead.get(path + "/invitations").json()} == {
            link["id"]: 1,
            different["id"]: 0,
        }
        assert all("token" not in i for i in lead.get(path + "/invitations").json())


def test_unavailable_invitations_and_project_isolation(settings):
    app = create_app(settings)
    with browser(app) as a, browser(app) as b, browser(app) as anonymous:
        register(a, "lead_a")
        register(b, "lead_b")
        pa, pb = create(a), create(b)
        link = invite(a, pa)
        assert accept(anonymous, link).status_code == 401
        assert b.delete(pa + "/invitations/" + link["id"]).status_code == 404
        assert b.delete(pb + "/invitations/" + link["id"]).status_code == 404
        pending = accept(b, link).json()
        assert approve(b, pb, pending).status_code == 404
        assert b.delete(pb + "/members/" + pending["id"]).status_code == 404
        assert a.delete(pa + "/invitations/" + link["id"]).status_code == 204
        assert a.delete(pa + "/invitations/" + link["id"]).status_code == 204
        expired = invite(a, pa)
        with app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute(
                "UPDATE invitations SET created_at=1, expires_at=2 WHERE id=?", (expired["id"],)
            )
        for invalid in (link, expired, {"token": "X" * 43}):
            r = accept(b, invalid)
            assert r.status_code == 404
            assert r.json()["error"]["code"] == "invitation_unavailable"
        with app.state.auth.database.transaction() as repo:
            conn = repo.connection
            assert conn.execute(
                "SELECT token_hash FROM invitations WHERE id=?", (link["id"],)
            ).fetchone() == (sha256(link["token"].encode()).hexdigest(),)
            assert conn.execute(
                "SELECT COUNT(*) FROM membership_events WHERE kind='invitation_revoked'"
            ).fetchone() == (1,)
            assert all(
                link["token"] not in row[0]
                for row in conn.execute("SELECT details FROM membership_events")
            )


def test_last_invitation_use_is_atomic(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as a, browser(app) as b:
        register(lead, "lead")
        register(a, "alice")
        register(b, "bob")
        path = create(lead)
        link = invite(lead, path)
        barrier = Barrier(2)

        def redeem(client):
            barrier.wait(timeout=5)
            return accept(client, link)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(redeem, (a, b)))
        assert sorted(r.status_code for r in responses) == [200, 404]
        winner = a if responses[0].status_code == 200 else b
        assert accept(winner, link).status_code == 200
        assert lead.get(path + "/invitations").json()[0]["uses"] == 1
        assert [m["state"] for m in lead.get(path + "/members").json()].count("pending") == 1


@pytest.mark.parametrize("remove", [False, True])
def test_departure_revokes_access_and_preserves_task_and_membership(settings, remove):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as guest:
        register(lead, "lead")
        register(guest, "alice")
        path = create(lead)
        link = invite(lead, path, max_uses=2)
        member = accept(guest, link).json()
        assert approve(lead, path, member).status_code == 200
        assert (
            lead.patch(path, json={"team": [{"name": "alice", "role": "designer"}]}).status_code
            == 200
        )
        task = lead.post(
            path + "/tasks",
            json={
                "title": "Legacy result",
                "assignee": "alice",
                "status": "done",
            },
        ).json()
        if remove:
            assert lead.delete(path + "/members/" + member["id"]).status_code == 204
        else:
            assert guest.post(path + "/leave").status_code == 204
        assert guest.get(ROOT + "/auth/me").status_code == 200
        assert guest.get(path).status_code == 404
        assert guest.get(path + "/tasks").status_code == 404
        assert lead.get(path + "/tasks").json() == [task]
        inactive = next(m for m in lead.get(path + "/members").json() if m["id"] == member["id"])
        assert inactive["state"] == ("removed" if remove else "left")
        assert accept(guest, link).status_code == 404
        fresh = accept(guest, invite(lead, path)).json()
        assert (fresh["id"], fresh["state"]) == (member["id"], "pending")


def test_transfer_requires_active_member_and_persists(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as guest, browser(app) as mentor:
        register(lead, "lead")
        register(guest, "alice")
        register(mentor, "mentor")
        path = create(lead)
        lead_id = lead.get(path + "/members").json()[0]["id"]
        assert lead.post(path + "/leave").status_code == 409
        assert lead.delete(path + "/members/" + lead_id).status_code == 409
        member = accept(guest, invite(lead, path)).json()
        mentor_membership = accept(mentor, invite(lead, path, "mentor")).json()
        assert approve(lead, path, mentor_membership).status_code == 200
        for rejected in (member["id"], mentor_membership["id"], lead_id):
            assert (
                lead.post(path + "/transfer-ownership", json={"member_id": rejected}).status_code
                == 409
            )
        assert approve(lead, path, member).status_code == 200
        with app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute(
                """CREATE TRIGGER stop_transfer BEFORE INSERT ON membership_events
                   WHEN NEW.kind = 'ownership_transferred'
                   BEGIN SELECT RAISE(ABORT, 'test'); END"""
            )
        body = {"member_id": member["id"]}
        assert lead.post(path + "/transfer-ownership", json=body).status_code == 409
        assert lead.get(path + "/invitations").status_code == 200
        assert guest.get(path + "/invitations").status_code == 403
        with app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute("DROP TRIGGER stop_transfer")
        assert lead.post(path + "/transfer-ownership", json=body).json()["role"] == "teamlead"
        assert lead.post(path + "/invitations", json={"role": "member"}).status_code == 403
        assert lead.post(path + "/leave").status_code == 204
        cookie = guest.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: cookie}) as restarted:
        assert restarted.get(path).status_code == 200
        assert restarted.get(path + "/invitations").status_code == 200
        members = restarted.get(path + "/members").json()
        assert [m["id"] for m in members if m["role"] == "teamlead"] == [member["id"]]


def test_invitation_accept_rolls_back_with_audit_event(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as guest:
        register(lead, "lead")
        register(guest, "guest")
        path = create(lead)
        link = invite(lead, path)
        db = app.state.auth.database
        with db.transaction(write=True) as repo:
            repo.connection.execute(
                """CREATE TRIGGER stop_request BEFORE INSERT ON membership_events
                   WHEN NEW.kind = 'membership_requested'
                   BEGIN SELECT RAISE(ABORT, 'test'); END"""
            )
        assert accept(guest, link).status_code == 409
        assert lead.get(path + "/invitations").json()[0]["uses"] == 0
        assert len(lead.get(path + "/members").json()) == 1
        with db.transaction(write=True) as repo:
            assert repo.connection.execute(
                "SELECT COUNT(*) FROM invitation_redemptions"
            ).fetchone() == (0,)
            repo.connection.execute("DROP TRIGGER stop_request")
        assert accept(guest, link).json()["state"] == "pending"


def test_rechecks_legacy_access_inside_transaction(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as guest:
        register(lead, "lead")
        registered = register(guest, "guest").json()
        path = create(lead)
        member = accept(guest, invite(lead, path)).json()
        approve(lead, path, member)
        original = app.state.auth.project_role

        def revoke_after_http_check(user_id, project_id):
            role = original(user_id, project_id)
            if user_id == registered["id"]:
                with app.state.auth.database.transaction(write=True) as repo:
                    repo.connection.execute(
                        "UPDATE project_memberships SET state='removed' WHERE id=?", (member["id"],)
                    )
            return role

        monkeypatch.setattr(app.state.auth, "project_role", revoke_after_http_check)
        assert guest.get(path + "/tasks").status_code == 404
        assert lead.get(path + "/tasks").status_code == 200


def test_atomic_v3_migration_and_backfill(settings, monkeypatch):
    db = Database(settings.database_path)
    with closing(db.connect()) as conn, conn:
        for statement in (*SCHEMA, *IDENTITY_SCHEMA):
            conn.execute(statement)
        conn.execute("INSERT INTO users VALUES ('u', 'alice', 'Alice', 'fixture')")
        conn.execute("INSERT INTO projects VALUES ('p', ?)", ('{"name":"old"}',))
        conn.execute("INSERT INTO project_memberships VALUES ('m', 'p', 'u', 'teamlead')")
        conn.execute("PRAGMA user_version=3")
    with monkeypatch.context() as patch:
        patch.setattr(store, "MEMBERSHIP_SCHEMA", (*store.MEMBERSHIP_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (3,)
        assert conn.execute("SELECT * FROM project_memberships").fetchone() == (
            "m",
            "p",
            "u",
            "teamlead",
        )
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='invitations'").fetchone()
            is None
        )
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (36,)
        assert conn.execute("SELECT * FROM project_memberships").fetchone() == (
            "m",
            "p",
            "u",
            "teamlead",
            "active",
        )
        assert repo.project_page(0, 10, "u") == [{"name": "old"}]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_rechecks_legacy_write_after_transfer(settings, monkeypatch):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as guest:
        owner = register(lead, "lead").json()
        register(guest, "guest")
        path = create(lead)
        member = accept(guest, invite(lead, path)).json()
        assert approve(lead, path, member).status_code == 200
        original = app.state.auth.project_role

        def transfer_after_http_check(user_id, project_id):
            role = original(user_id, project_id)
            if user_id == owner["id"] and role == "teamlead":
                app.state.memberships.transfer(project_id, user_id, member["id"])
            return role

        monkeypatch.setattr(app.state.auth, "project_role", transfer_after_http_check)
        assert lead.post(path + "/tasks", json={"title": "Blocked stale write"}).status_code == 403
        assert guest.get(path + "/tasks").json() == []
