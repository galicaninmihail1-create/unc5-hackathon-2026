import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from time import time
from uuid import uuid4

import pytest
from conftest import CSRF
from fastapi.testclient import TestClient

from backend.api.auth import COOKIE
from backend.assign_legacy_owner import assign_owner
from backend.database import store
from backend.database.store import SCHEMA, Database
from backend.main import create_app

ROOT = "/api/v1"
PASSWORD = "a test password with spaces "


def browser(app, **kwargs):
    return TestClient(app, base_url="https://testserver", headers=CSRF, **kwargs)


def register(client, username):
    response = client.post(
        ROOT + "/auth/register",
        json={"username": username, "password": PASSWORD, "display_name": username},
    )
    assert response.status_code == 201, response.text
    return response


def credentials(username, password=PASSWORD):
    return {"username": username, "password": password}


def test_session_lifecycle_and_hashes(settings):
    app = create_app(settings)
    with browser(app) as client:
        signed_in = register(client, "Alice")
        identity = signed_in.json()
        assert identity == {"id": identity["id"], "username": "alice", "display_name": "Alice"}
        cookie_header = signed_in.headers["set-cookie"]
        for item in (COOKIE + "=", "HttpOnly", "Secure", "SameSite=lax", "Path=/"):
            assert item in cookie_header
        assert "Domain=" not in cookie_header
        original = client.cookies[COOKIE]
        with app.state.auth.database.transaction() as repo:
            assert (
                repo.connection.execute("SELECT password_hash FROM users")
                .fetchone()[0]
                .startswith("$argon2id$")
            )
            assert repo.connection.execute("SELECT token_hash FROM sessions").fetchone() == (
                sha256(original.encode()).hexdigest(),
            )
        duplicate = client.post(
            ROOT + "/auth/register",
            json=credentials("ALICE") | {"display_name": "Duplicate"},
        )
        assert duplicate.status_code == 409
        invalid = client.post(ROOT + "/auth/login", json=credentials("alice", "incorrect"))
        unknown = client.post(ROOT + "/auth/login", json=credentials("unknown", "incorrect"))
        assert invalid.status_code == unknown.status_code == 401
        assert invalid.json() == unknown.json()
        assert client.get(ROOT + "/auth/me").json() == identity
        assert client.post(ROOT + "/auth/login", json=credentials("ALICE")).status_code == 200
        current = client.cookies[COOKIE]
        assert original != current
        for rejected in (original, "X" * 43, "malformed"):
            with browser(app, cookies={COOKIE: rejected}) as other:
                assert other.get(ROOT + "/auth/me").status_code == 401

    with browser(create_app(settings), cookies={COOKIE: current}) as restarted:
        assert restarted.get(ROOT + "/auth/me").json() == identity
        assert restarted.post(ROOT + "/auth/logout").status_code == 204
        assert (
            restarted.get(ROOT + "/auth/me", headers={"Cookie": f"{COOKIE}={current}"}).status_code
            == 401
        )
        register(restarted, "bob")
        with restarted.app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute("UPDATE sessions SET expires_at = ?", (int(time()),))
        assert restarted.get(ROOT + "/auth/me").status_code == 401


def test_login_rate_limit_is_persistent_and_expires(settings):
    with browser(create_app(settings)) as client:
        register(client, "alice")
        for _ in range(5):
            assert (
                client.post(ROOT + "/auth/login", json=credentials("alice", "bad")).status_code
                == 401
            )
    with browser(create_app(settings)) as client:
        blocked = client.post(ROOT + "/auth/login", json=credentials("ALICE"))
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) > 0
        with client.app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute("UPDATE auth_attempts SET expires_at = ?", (int(time()),))
        assert client.post(ROOT + "/auth/login", json=credentials("alice")).status_code == 200


def test_all_mutations_require_csrf_marker_and_trusted_origin(settings):
    app = create_app(settings)
    with TestClient(app, base_url="https://testserver") as client:
        body = credentials("alice") | {"display_name": "Alice"}
        assert client.post(ROOT + "/auth/register", json=body).status_code == 403
        cross_site = CSRF | {"Origin": "https://unknown.example"}
        assert (
            client.post(ROOT + "/auth/register", json=body, headers=cross_site).status_code == 403
        )
        trusted = CSRF | {"Origin": settings.cors_origins[0]}
        assert client.post(ROOT + "/auth/register", json=body, headers=trusted).status_code == 201
        assert client.post(ROOT + "/auth/login", json=body, headers=cross_site).status_code == 403
        assert client.post(ROOT + "/auth/logout").status_code == 403
        assert (
            client.post(
                ROOT + "/projects", json={"name": "Blocked"}, headers=cross_site
            ).status_code
            == 403
        )
        assert client.post(ROOT + "/projects", json={"name": "Blocked"}).status_code == 403
        assert (
            client.post(ROOT + "/projects", json={"name": "OK"}, headers=trusted).status_code == 201
        )
        assert client.get(ROOT + "/projects").status_code == 200
        assert client.get(ROOT + "/auth/me").status_code == 200


def test_every_project_route_denies_anonymous_client_and_nonmember(settings):
    app = create_app(settings)
    with browser(app) as owner, browser(app) as other, browser(app) as anonymous:
        register(owner, "alice")
        register(other, "bob")
        project = owner.post(ROOT + "/projects", json={"name": "Alice"}).json()
        separate = other.post(ROOT + "/projects", json={"name": "Bob"}).json()
        assert other.get(ROOT + "/projects").json() == [separate]
        assert owner.get(ROOT + "/projects").json() == [project]
        assert anonymous.get(ROOT + "/health").json() == {"status": "ok"}
        paths = anonymous.get("/openapi.json").json()["paths"]
        checked = 0
        for path, operations in paths.items():
            if not path.startswith(ROOT + "/projects"):
                continue
            url = path.format(
                project_id=project["id"],
                task_id="other",
                blocker_id="other",
                revision_id="other",
                resource_id="other",
                requirement_id="other",
                milestone_id="other",
                evidence_id="other",
                sprint_id="other",
                ceremony_id="other",
                invitation_id="other",
                version_id="other",
                version=1,
                concept_id="other",
                job_id="other",
                proposal_id="other",
                delegation_id="other",
                action="accept",
                tool_id="codex",
                session_id=project["id"],
                feedback_id=project["id"],
                support_id=project["id"],
                export_id=project["id"],
                member_id="other",
                thread_id=project["id"],
                message_id=project["id"],
                group_id=project["id"],
                dispute_id=project["id"],
                question_id=project["id"],
                excerpt_id=project["id"],
                result_id=project["id"],
                package_id="synthetic",
                memory_id=project["id"],
                kind="idea" if "/artifacts/" in path else "daily",
            )
            for method in operations:
                body = (
                    {"expected_version": 0, "data": {}}
                    if path.endswith("/skills/me")
                    else {"expected_version": 0, "event": {}}
                    if path.endswith("/event")
                    else {"expected_version": 0}
                    if path.endswith("/confirm-team")
                    else {}
                )
                assert anonymous.request(method, url, json=body).status_code == 401, (method, url)
                if "{project_id}" in path:
                    assert other.request(method, url, json=body).status_code == 404, (method, url)
                checked += 1
        assert checked >= 22
        assert owner.get(ROOT + "/projects/" + project["id"]).json() == project


def test_membership_does_not_authorize_foreign_child_ids(settings):
    app = create_app(settings)
    with browser(app) as owner, browser(app) as other:
        register(owner, "alice")
        register(other, "bob")
        a = owner.post(ROOT + "/projects", json={"name": "A"}).json()["id"]
        b = other.post(ROOT + "/projects", json={"name": "B"}).json()["id"]
        home, foreign = f"{ROOT}/projects/{a}", f"{ROOT}/projects/{b}"
        task = other.post(foreign + "/tasks", json={"title": "B task"}).json()["id"]
        plan = {
            "name": "B sprint",
            "goal": "Test",
            "start_date": "2026-12-10",
            "end_date": "2026-12-11",
            "task_ids": [task],
        }
        sprint = other.post(foreign + "/sprints", json=plan).json()["id"]
        demo = {"sprint_id": sprint, "occurred_on": "2026-12-10", "data": {}}
        ceremony = other.post(foreign + "/ceremonies/demo", json=demo).json()["id"]
        local_sprint = owner.post(home + "/sprints", json=plan | {"task_ids": []}).json()["id"]
        assert owner.patch(home + "/tasks/" + task, json={"status": "done"}).status_code == 404
        assert owner.delete(home + "/tasks/" + task).status_code == 404
        assert owner.post(home + "/sprints", json=plan).status_code == 404
        assert owner.put(home + "/sprints/" + sprint, json=plan).status_code == 404
        assert owner.post(home + "/ceremonies/demo", json=demo).status_code == 404
        assert (
            owner.put(
                home + "/ceremonies/demo/" + ceremony, json=demo | {"sprint_id": local_sprint}
            ).status_code
            == 404
        )


@pytest.mark.parametrize("role", ["member", "mentor"])
def test_scoped_roles_and_no_self_promotion(settings, role):
    app = create_app(settings)
    with browser(app) as owner, browser(app) as visitor:
        register(owner, "alice")
        user = register(visitor, "bob").json()
        created = owner.post(
            ROOT + "/projects", json={"name": "Demo", "team": [{"name": "bob", "role": "teamlead"}]}
        ).json()
        path = ROOT + "/projects/" + created["id"]
        assert visitor.get(path).status_code == 404
        with app.state.auth.database.transaction(write=True) as repo:
            repo.connection.execute(
                "INSERT INTO project_memberships (id, project_id, user_id, role) "
                "VALUES (?, ?, ?, ?)",
                (str(uuid4()), created["id"], user["id"], role),
            )
        assert visitor.get(path).status_code == 200
        assert visitor.get(ROOT + "/projects").json() == [created]
        assert visitor.get(path + "/coach").status_code == (200 if role == "member" else 403)
        forged = {"team": [{"name": "bob", "role": "teamlead"}], "system_role": "teamlead"}
        assert visitor.patch(path, json=forged).status_code == 403
        assert owner.patch(path, json=forged).status_code == 422
        assert (
            visitor.post(path + "/coach", json={"mode": "idea", "message": "Test"}).status_code
            == 403
        )
        assert visitor.delete(path).status_code == 403


def test_project_creation_rolls_back_if_owner_write_fails(settings):
    app = create_app(settings)
    with browser(app, raise_server_exceptions=False) as client:
        user = register(client, "alice").json()
        db = app.state.auth.database
        with db.transaction(write=True) as repo:
            repo.connection.execute(
                """CREATE TRIGGER reject_membership BEFORE INSERT ON project_memberships
                   BEGIN SELECT RAISE(ABORT, 'test membership failure'); END"""
            )
        assert client.post(ROOT + "/projects", json={"name": "Example"}).status_code == 409
        with db.transaction(write=True) as repo:
            assert repo.connection.execute("SELECT COUNT(*) FROM projects").fetchone() == (0,)
            repo.connection.execute("DROP TRIGGER reject_membership")
        response = client.post(ROOT + "/projects", json={"name": "Example"})
        assert response.status_code == 201
        with db.transaction() as repo:
            assert repo.connection.execute(
                "SELECT project_id, user_id, role FROM project_memberships"
            ).fetchone() == (response.json()["id"], user["id"], "teamlead")


def legacy_database(settings):
    project, task, sprint = (str(uuid4()) for _ in range(3))
    with closing(Database(settings.database_path).connect()) as conn, conn:
        for statement in SCHEMA:
            conn.execute(statement)
        project_data = {
            "name": "Legacy",
            "description": "",
            "id": project,
            "team": [],
            "created_at": "2026-12-09T15:00:00Z",
            "updated_at": "2026-12-09T15:00:00Z",
        }
        conn.execute("INSERT INTO projects VALUES (?, ?)", (project, json.dumps(project_data)))
        conn.execute(
            "INSERT INTO sprints VALUES (?, ?, ?)", (sprint, project, '{"result":{"done":1}}')
        )
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, NULL, "
            "json_object('sprint_id', ?, 'status', 'done'))",
            (task, project, sprint, sprint),
        )
        conn.execute(
            "INSERT INTO artifacts VALUES (?, 'idea', 2, 'historical', ?)",
            (project, '{"problem":"original"}'),
        )
        conn.execute("PRAGMA user_version=2")
    return project


def snapshot(db):
    with closing(db.connect()) as conn:
        return [
            conn.execute(f"SELECT * FROM {table}").fetchall()
            for table in ("projects", "tasks", "sprints", "artifacts")
        ]


def test_v2_migration_preserves_data_and_requires_local_assignment(settings):
    project = legacy_database(settings)
    db = Database(settings.database_path)
    old = snapshot(db)
    with browser(create_app(settings)) as client:
        user = register(client, "alice").json()
        assert client.get(ROOT + "/projects").json() == []
        assert client.get(ROOT + "/projects/" + project).status_code == 404
        with pytest.raises(ValueError, match="Пользователь не найден"):
            assign_owner(db, project, str(uuid4()))
        assign_owner(db, project, user["id"])
        with pytest.raises(ValueError, match="без участников"):
            assign_owner(db, project, user["id"])
        assert client.get(ROOT + "/projects/" + project).json()["name"] == "Legacy"
        assert [p["id"] for p in client.get(ROOT + "/projects").json()] == [project]
        with db.transaction() as repo:
            assert repo.connection.execute("PRAGMA user_version").fetchone() == (42,)
    db.initialize()
    assert snapshot(db) == old


def test_v3_migration_rolls_back_after_creating_tables(settings, monkeypatch):
    legacy_database(settings)
    db = Database(settings.database_path)
    old = snapshot(db)
    with monkeypatch.context() as patch:
        patch.setattr(store, "IDENTITY_SCHEMA", (*store.IDENTITY_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='users'").fetchone() is None
    assert snapshot(db) == old
    db.initialize()
    assert snapshot(db) == old
