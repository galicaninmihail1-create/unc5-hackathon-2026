"""Deadline and blocker notices use current facts and recipient-scoped inboxes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from test_auth import browser, register
from test_execution import add, materialize, resolve, route
from test_planning import create_app
from test_verification import critical_plan, require

from backend.services import hako_proactive

FEED = "/api/v1/notifications"
DEFENSE = {"defense_review_due", "defense_critical_risk"}
REMINDER = "critical_blocker_reminder"


def notices(client, project, kinds):
    return [
        item
        for item in require(client.get(FEED, params={"project_id": project}), 200)["items"]
        if item["kind"] in kinds
    ]


def test_deadline_scan_delivers_once_and_updates_only_for_current_critical_risk(
    settings, monkeypatch
):
    from backend.services import planning

    instant = [datetime.fromisoformat("2026-12-11T11:05:00+05:00")]
    monkeypatch.setattr(planning, "now", lambda: instant[0].isoformat())
    app = create_app(settings)
    database = app.state.auth.database
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        reviewer = register(teammate, "reviewer").json()["id"]
        path, _, (task, _) = materialize(
            lead, member=teammate, change=critical_plan(lead, reviewer)
        )
        project = path.rsplit("/", 1)[-1]

        def scan():
            hako_proactive.scan(database, settings, now=int(instant[0].timestamp()))

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: scan(), range(2)))
        prior = notices(lead, project, DEFENSE)
        assert [row["kind"] for row in prior] == ["defense_review_due"]
        assert notices(teammate, project, DEFENSE) == []

        instant[0] = datetime.fromisoformat("2026-12-11T11:50:00+05:00")
        url = route(path, task)
        card = require(add(lead, url, 1, "PRIVATE_EXPLANATION_FOR_FIX"), 200)
        critical = notices(lead, project, DEFENSE)
        assert [row["kind"] for row in critical] == ["defense_critical_risk"]
        assert critical[0]["severity"] == "critical"
        assert critical[0]["basis"]["affected_task_ids"] == [task["id"]]
        assert "PRIVATE_EXPLANATION_FOR_FIX" not in str(critical)
        assert notices(teammate, project, DEFENSE) == []
        scan()
        assert notices(lead, project, DEFENSE) == critical

        blocker = next(b["id"] for b in card["execution"]["blockers"] if b["source"] == "manual")
        require(resolve(lead, url, blocker, 2), 200)
        assert all(
            row["kind"] != "defense_critical_risk" for row in notices(lead, project, DEFENSE)
        )
        instant[0] = datetime.fromisoformat("2026-12-11T13:05:00+05:00")
        scan()
        assert notices(lead, project, DEFENSE) == []


def test_blocker_reminder_is_private_and_stops_when_obstacle_is_resolved(settings, monkeypatch):
    from backend.services import planning

    instant = datetime.fromisoformat("2026-12-09T12:00:00+05:00")
    monkeypatch.setattr(planning, "now", lambda: instant.isoformat())
    app = create_app(settings)
    with browser(app) as lead, browser(app) as teammate:
        register(lead, "lead")
        reviewer = register(teammate, "reviewer").json()["id"]
        path, _, (task, _) = materialize(
            lead, member=teammate, change=critical_plan(lead, reviewer)
        )
        project = path.rsplit("/", 1)[-1]
        url = route(path, task)
        card = require(add(lead, url, 1, "A check is still blocked"), 200)
        threshold = int(instant.timestamp()) + hako_proactive.FOLLOW_UP_SECONDS
        database = app.state.auth.database

        hako_proactive.scan(database, settings, now=threshold - 1)
        assert not notices(lead, project, {REMINDER})
        hako_proactive.scan(database, settings, now=threshold)
        reminder = notices(lead, project, {REMINDER})
        assert [row["task_id"] for row in reminder] == [task["id"]]
        assert notices(teammate, project, {REMINDER}) == []
        hako_proactive.scan(database, settings, now=threshold + 300)
        assert notices(lead, project, {REMINDER}) == reminder
        blocker = next(b["id"] for b in card["execution"]["blockers"] if b["source"] == "manual")
        require(resolve(lead, url, blocker, 2), 200)
        hako_proactive.scan(database, settings, now=threshold + 600)
        assert not notices(lead, project, {REMINDER})
