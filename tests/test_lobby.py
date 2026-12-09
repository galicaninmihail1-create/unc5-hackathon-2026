import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from test_auth import ROOT, browser, register
from test_memberships import accept, approve, create, invite

from backend.api.auth import COOKIE
from backend.database import store
from backend.database.identity import IDENTITY_SCHEMA
from backend.database.membership import MEMBERSHIP_SCHEMA
from backend.database.store import SCHEMA, Database
from backend.main import create_app

EVENT = {
    "team_name": "Team Alpha",
    "event_name": "Hackathon",
    "expected_participants": 1,
    "starts_at": "2026-12-10T12:00:00+05:00",
    "submission_deadline": "2026-12-11T12:00:00+05:00",
    "defense_at": "2026-12-11T13:00:00+05:00",
    "timezone": "Asia/Yekaterinburg",
    "constraints": "One demo",
}
INTERVAL = {"start": "2026-12-10T12:00:00+05:00", "end": "2026-12-10T14:00:00+05:00"}
SKILLS = {
    "hackathon_experience": "none",
    "technical_level": "none",
    "ai_experience": "none",
    "preferred_directions": ["backend"],
    "availability": [INTERVAL],
}


def joined(owner, client, path, role="member"):
    pending = accept(client, invite(owner, path, role)).json()
    response = approve(owner, path, pending)
    assert response.status_code == 200
    return response.json()


def save_event(client, path, version=0, **changes):
    return client.put(path + "/event", json={"expected_version": version, "event": EVENT | changes})


def save_skills(client, path, version=0, **changes):
    return client.put(
        path + "/skills/me", json={"expected_version": version, "data": SKILLS | changes}
    )


def snapshot(client, path):
    result = client.get(path + "/lobby")
    assert result.status_code == 200, result.text
    return result.json()


def confirm(client, path, version, reason=""):
    return client.post(
        path + "/lobby/confirm-team", json={"expected_version": version, "reason": reason}
    )


def assign(client, path, task, member_id, version=0):
    return client.put(
        path + "/tasks/" + task["id"] + "/assignment",
        json={"expected_version": version, "assignee_membership_id": member_id},
    )


def test_create_project_with_event_and_validate_settings(client):
    response = client.post(ROOT + "/projects", json={"name": "Product", "event": EVENT})
    assert response.status_code == 201
    project = response.json()
    assert project["name"] == "Product"
    assert project["event"]["starts_at"] == "2026-12-10T07:00:00Z"
    assert project["event"]["defense_at"] == "2026-12-11T08:00:00Z"
    assert project["event"]["timezone"] == "Asia/Yekaterinburg"
    path = ROOT + "/projects/" + project["id"]
    for change in (
        {"starts_at": "2026-12-12T07:00:00Z"},
        {"starts_at": "2026-12-10T07:00:00"},
        {"starts_at": 1765000000},
        {"timezone": "Mars/Central"},
        {"defense_at": "2026-12-09T08:00:00Z"},
    ):
        assert save_event(client, path, **change).status_code == 422
    assert save_event(client, path, constraints="Revised").json()["event_version"] == 1
    assert save_event(client, path, constraints="Stale").status_code == 409
    assert snapshot(client, path)["missing_event_fields"] == []


def test_draft_privacy_and_self_reported_skills(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        register(lead, "leader")
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        save_event(lead, path)
        membership = joined(lead, member, path)
        joined(lead, mentor, path, "mentor")
        assert member.get(path + "/skills/me").json()["complete"] is False
        draft = member.put(
            path + "/skills/me",
            json={"expected_version": 0, "data": {"private_constraints": "Private family reason"}},
        )
        assert draft.json()["complete"] is False
        profile = save_skills(
            member,
            path,
            1,
            private_constraints="Private family reason",
            planning_constraints="Available in the morning",
        ).json()
        assert profile["data"]["availability"][0]["start"] == "2026-12-10T07:00:00Z"
        assert profile["complete"] is True
        assert profile["data"]["hackathon_experience"] == "none"
        assert member.get(path + "/skills/me").json() == profile
        planning = next(
            row
            for row in lead.get(path + "/skills").json()
            if row["membership_id"] == membership["id"]
        )
        assert planning["data"]["planning_constraints"] == "Available in the morning"
        assert "private_constraints" not in planning["data"]
        assert member.get(path + "/skills").status_code == 403
        assert mentor.get(path + "/skills").status_code == 403
        assert mentor.get(path + "/skills/me").status_code == 403
        assert "Private family reason" not in mentor.get(path + "/lobby").text
        assert lead.put(path + "/skills/" + membership["id"], json={}).status_code == 404
        assert (
            lead.put(
                path + "/skills/me",
                json={
                    "expected_version": 0,
                    "data": {},
                    "membership_id": membership["id"],
                },
            ).status_code
            == 422
        )
        assert save_skills(member, path, 1).status_code == 409


@pytest.mark.parametrize(
    "availability",
    [
        [{"start": "2026-12-10T07:00:00Z", "end": "2026-12-10T06:00:00Z"}],
        [{"start": "2026-12-10T07:00:00", "end": "2026-12-10T08:00:00Z"}],
        [{"start": 1796890000, "end": "2026-12-10T08:00:00Z"}],
        [INTERVAL, INTERVAL],
        [{"start": "2026-12-10T05:00:00Z", "end": "2026-12-10T06:00:00Z"}],
    ],
)
def test_availability_validation(client, project, availability):
    path = ROOT + "/projects/" + project["id"]
    assert save_event(client, path).status_code == 200
    assert save_skills(client, path, availability=availability).status_code == 422
    assert client.get(path + "/skills/me").json()["version"] == 0


def test_avatar_defaults_update_and_scope(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member:
        user = register(lead, "leader").json()
        register(member, "member")
        path = create(lead)
        joined(lead, member, path)
        url = ROOT + "/users/me/avatar"
        default = lead.get(url).json()
        assert default["version"] == 0 and default["data"]["expression"] == "neutral"
        changed = {"expected_version": 0, "data": {"body": "square", "color": "#BD76D7"}}
        assert lead.put(url, json=changed).json()["version"] == 1
        assert lead.put(url, json=changed).status_code == 409
        assert member.put(url, json=changed | {"user_id": user["id"]}).status_code == 422
        assert member.get(url).json() == default
        owner = next(m for m in snapshot(member, path)["members"] if m["user_id"] == user["id"])
        assert owner["avatar"]["body"] == "square"


def test_confirmation_and_pending_isolation(settings):
    app = create_app(settings)
    with browser(app) as lead, browser(app) as member, browser(app) as mentor:
        owner = register(lead, "leader").json()
        register(member, "member")
        register(mentor, "mentor")
        path = create(lead)
        save_event(lead, path)
        save_skills(lead, path)
        initial = snapshot(lead, path)
        assert initial["active_participants"] == 1
        assert initial["mentor_connected"] is False
        assert initial["composition_conditions"] == []
        done = confirm(lead, path, initial["lobby_version"]).json()
        assert done["confirmation_status"] == "confirmed"
        assert done["confirmation"]["author_id"] == owner["id"]
        assert done["confirmation"]["incomplete"] is False
        assert done["case_status"] == "missing"
        assert done["case_analysis_status"] == "unavailable"
        assert done["requirements_status"] == "missing"
        assert done["ready_for_planning"] is False
        request = accept(member, invite(lead, path)).json()
        own = member.get(path + "/membership/me").json()
        assert own == {
            "id": request["id"],
            "project_id": request["project_id"],
            "role": "member",
            "state": "pending",
        }
        assert member.get(path + "/lobby").status_code == 404
        assert member.get(path + "/skills/me").status_code == 404
        assert snapshot(lead, path)["pending_count"] == 1
        assert approve(lead, path, request).status_code == 200
        joined(lead, mentor, path, "mentor")
        changed = snapshot(lead, path)
        assert changed["active_participants"] == 2 and changed["mentor_connected"]
        assert changed["confirmation_status"] == "needs_review"
        assert changed["confirmation"]["id"] == done["confirmation"]["id"]
        assert snapshot(member, path)["pending_count"] is None
        assert confirm(lead, path, initial["lobby_version"]).status_code == 409
        assert confirm(lead, path, changed["lobby_version"]).status_code == 422
        incomplete = confirm(lead, path, changed["lobby_version"], "Start with current team")
        assert incomplete.json()["confirmation"]["incomplete"]
        assert snapshot(member, path)["confirmation"]["reason"] is None
        assert confirm(lead, path, changed["lobby_version"], "Changed reason").status_code == 409
        assert save_event(lead, path, version=1, expected_participants=3).status_code == 200
        projected = snapshot(lead, path)
        assert projected["confirmation_status"] == "needs_review"
        assert "participants_missing" in projected["composition_conditions"]


@pytest.mark.parametrize("remove", [False, True])
def test_stable_assignment_lifecycle(settings, remove):
    app = create_app(settings)
    with (
        browser(app) as lead,
        browser(app) as member,
        browser(app) as mentor,
        browser(app) as other,
    ):
        register(lead, "leader")
        register(member, "alice")
        register(mentor, "mentor")
        register(other, "other")
        path = create(lead)
        profile = joined(lead, member, path)
        mentor_profile = joined(lead, mentor, path, "mentor")
        other_project = create(other)
        foreign = other.get(other_project + "/members").json()[0]
        assert (
            lead.patch(path, json={"team": [{"name": "alice", "role": "dev"}]}).status_code == 200
        )
        old = lead.post(path + "/tasks", json={"title": "Legacy", "assignee": "alice"}).json()
        assert old["assignee_membership_id"] is None and old["needs_assignment"]
        assert assign(lead, path, old, mentor_profile["id"]).status_code == 422
        assert assign(lead, path, old, foreign["id"]).status_code == 422
        assert assign(member, path, old, profile["id"]).status_code == 403
        new = assign(lead, path, old, profile["id"]).json()
        assert new["assignee_membership_id"] == profile["id"] and not new["needs_assignment"]
        assert assign(lead, path, old, None).status_code == 409
        finished = lead.post(
            path + "/tasks",
            json={
                "title": "Done",
                "status": "done",
                "assignee_membership_id": profile["id"],
            },
        ).json()
        if remove:
            assert lead.delete(path + "/members/" + profile["id"]).status_code == 204
        else:
            assert member.post(path + "/leave").status_code == 204
        after = {t["id"]: t for t in lead.get(path + "/tasks").json()}
        assert after[old["id"]]["assignee_membership_id"] is None
        assert after[old["id"]]["needs_assignment"] is True
        assert after[finished["id"]]["assignee_membership_id"] == profile["id"]
        assert after[finished["id"]]["status"] == "done"
        assert after[finished["id"]]["needs_assignment"] is False
        assert assign(lead, path, old, profile["id"], 2).status_code == 422
        assert joined(lead, member, path)["id"] == profile["id"]
        assert {t["id"]: t for t in lead.get(path + "/tasks").json()} == after
        assert lead.patch(path + "/tasks/" + finished["id"], json={"status": "review"}).json()[
            "needs_assignment"
        ]
        assert assign(lead, path, old, profile["id"], 2).json()["assignment_version"] == 3


def test_concurrent_profile_updates_and_restart(settings):
    app = create_app(settings)
    with browser(app) as lead:
        register(lead, "leader")
        path = create(lead)
        save_event(lead, path)
        barrier = Barrier(2)

        def write(label):
            barrier.wait(timeout=5)
            return save_skills(lead, path, planning_constraints=label)

        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = list(pool.map(write, ("first", "second")))
        assert sorted(r.status_code for r in writes) == [200, 409]
        saved = next(r.json() for r in writes if r.status_code == 200)
        current = snapshot(lead, path)
        assert confirm(lead, path, current["lobby_version"]).status_code == 200
        lead.put(ROOT + "/users/me/avatar", json={"expected_version": 0, "data": {"body": "orb"}})
        token = lead.cookies[COOKIE]
    with browser(create_app(settings), cookies={COOKIE: token}) as restarted:
        assert restarted.get(path + "/skills/me").json() == saved
        assert snapshot(restarted, path)["confirmation_status"] == "confirmed"
        assert restarted.get(ROOT + "/users/me/avatar").json()["data"]["body"] == "orb"


def test_v5_migration_preserves_legacy_json_and_rolls_back(settings, monkeypatch):
    db = Database(settings.database_path)
    old = '{"name":"Old","description":"Original"}'
    with closing(db.connect()) as conn, conn:
        for statement in (*SCHEMA, *IDENTITY_SCHEMA, *MEMBERSHIP_SCHEMA):
            conn.execute(statement)
        conn.execute("INSERT INTO projects VALUES ('p', ?)", (old,))
        conn.execute("PRAGMA user_version=4")
    with monkeypatch.context() as patch:
        patch.setattr(store, "LOBBY_SCHEMA", (*store.LOBBY_SCHEMA, "INVALID DDL"))
        with pytest.raises(sqlite3.OperationalError):
            db.initialize()
    with closing(db.connect()) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='task_assignments'").fetchone()
            is None
        )
    db.initialize()
    db.initialize()
    with db.transaction() as repo:
        conn = repo.connection
        assert conn.execute("PRAGMA user_version").fetchone() == (6,)
        assert conn.execute("SELECT data FROM projects").fetchone() == (old,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
