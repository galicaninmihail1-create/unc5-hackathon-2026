"""Exercise the polling protocol through Uvicorn, independent cookies and loopback components."""

import argparse
import json
import socket
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from statistics import median
from threading import Thread

import httpx
from smoke_be007 import Producer, fake_callback, observe, start, stop
from test_auth import register
from test_execution import add, decision, materialize, resolve, route
from test_sync import INBOX, cards, feed, focus, person_for, snapshot, watch
from test_technical import exercise_integration
from test_verification import require


def listen(directory, name, ai=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    db = directory / (name + ".sqlite3")
    logs = directory / (name + "-uvicorn.log")
    return db, logs, port, start(db, port, ai, logs)


def client(port, **kwargs):
    base = f"http://127.0.0.1:{port}"
    return httpx.Client(base_url=base, headers={"Origin": base, "X-Hakai-CSRF": "1"}, **kwargs)


def integration(directory, server, name, *, ai=False, solo=False):
    db, logs, port, process = listen(directory, name, ai)
    Producer.version = 1
    log = directory / f"{name}-components.log"
    observed = observe(server, 1, log)
    lead_stage, team_notice = {}, None

    def upgrade():
        Producer.version = 2
        observe(server, 1, log, expected=404)
        return observe(server, 2, log)

    try:
        with client(port) as lead, client(port) as reviewer:
            decoded = None

            def inspect(stage, actor, path):
                nonlocal decoded, team_notice
                state = snapshot(actor, path)
                card_map = cards(state)
                cursor = state["cursor"]
                if stage == "before_plan":
                    assert not card_map
                    assert feed(actor, path, cursor)["events"] == []
                if stage == "approved":
                    assert card_map
                    assert state["work"]["project_readiness"]["state"] in {
                        "in_progress",
                        "needs_review",
                    }
                    lead_stage["initial"] = cursor
                if stage == "member":
                    decoded = cursor
                if stage in {"two_blockers", "one_blocker"}:
                    current = snapshot(reviewer, path)
                    blocked = [
                        row
                        for row in cards(current).values()
                        if row["status"] == "blocked" and row["work_status"] == "in_progress"
                    ]
                    assert len(blocked) == 1
                    assert len(blocked[0]["blockers"]) == (2 if stage == "two_blockers" else 1)
                    assert any(
                        "blocker" in event["kind"]
                        for event in feed(reviewer, path, decoded, limit=100)["events"]
                    )
                if stage == "awaiting_review":
                    notices = watch(reviewer, path, unread_only=True)
                    review = next(
                        row for row in notices["items"] if row["kind"] == "review_requested"
                    )
                    assert (
                        next(row for row in card_map.values() if row["id"] == review["task_id"])[
                            "status"
                        ]
                        == "review"
                    )
                    assert (
                        require(reviewer.post(INBOX + f"/{review['id']}/read"), 200)["marked_count"]
                        == 1
                    )
                    assert cards(snapshot(lead, path))[review["task_id"]]["status"] == "review"
                if stage == "critical_started":
                    current = next(
                        row for row in card_map.values() if row["priority"] == "critical"
                    )
                    changed = require(focus(lead, path, current["id"], 0, "sync-focus"), 200)
                    assert focus(lead, path, current["id"], 0, "sync-focus").json() == changed
                    peer = snapshot(reviewer if not solo else lead, path)
                    assert person_for(peer, changed["membership_id"])["published_focus"] == changed
                    assert peer["work"]["progress"] == state["work"]["progress"]
                    assert (
                        sum(
                            row["kind"] == "work_focus_changed"
                            for row in feed(lead, path, cursor, limit=100)["events"]
                        )
                        == 1
                    )
                if stage in {"hako_queued", "hako_needs_review"}:
                    expected = "queued" if stage == "hako_queued" else "needs_review"
                    assert any(
                        activity["state"] == expected and activity["operation"] == "result_review"
                        for activity in state["work"]["world"]["hako_activity"]
                    )
                    assert state["work"]["progress"]["critical_readiness"]["numerator"] == 0
                    if stage == "hako_needs_review":
                        assert any(
                            row["kind"] == "hako_proposal_ready"
                            for row in watch(lead, path)["items"]
                        )
                if stage == "confirmed":
                    assert state["work"]["project_readiness"]["state"] == "ready"
                    assert state["work"]["progress"]["mandatory_requirements"]["numerator"] == 1
                    assert any(
                        row["kind"] == "milestone_confirmed"
                        for row in feed(lead, path, lead_stage["initial"], limit=100)["events"]
                    )
                    team_notice = next(
                        row
                        for row in watch(lead, path)["items"]
                        if row["kind"] == "milestone_confirmed"
                    )
                    require(lead.post(INBOX + f"/{team_notice['id']}/read"), 200)
                    if not solo:
                        # Close the observer connection while preserving the reviewer session.
                        with client(port, cookies=reviewer.cookies) as peer:
                            current = snapshot(peer, path)
                            assert current["work"]["project_readiness"]["state"] == "ready"
                            decoded = current["cursor"]
                if stage == "stale" and not solo:
                    with client(port, cookies=reviewer.cookies) as recovered:
                        current = snapshot(recovered, path)
                        assert current["work"]["project_readiness"]["state"] == "needs_review"
                        assert any(
                            row["kind"] in {"contract_changed", "scenario_needs_review"}
                            for row in watch(recovered, path)["items"]
                        )
                        assert feed(recovered, path, current["cursor"])["events"] == []
                        changes = feed(recovered, path, decoded, limit=100)["events"]
                        assert any(row["kind"] == "milestone_needs_review" for row in changes)
                        assert any(
                            row["phase"] == "testing" and row["status"] == "in_progress"
                            for row in cards(current).values()
                        )
                if stage == "restored":
                    assert state["work"]["project_readiness"]["state"] == "ready"
                print(name, stage, len(card_map), flush=True)

            result = exercise_integration(
                lead,
                None if solo else reviewer,
                observed=observed,
                chain=not solo,
                run_fake=fake_callback(db, inspect) if ai else None,
                observe_upgrade=upgrade if not solo else None,
                inspect_work=inspect,
            )
            path = result[0]
            if not solo:
                old = snapshot(reviewer, path)
                lead.delete(path + "/members/" + old["access"]["membership_id"]).raise_for_status()
                assert (
                    reviewer.get(path + "/events", params={"after": old["cursor"]}).status_code
                    == 404
                )
                assert reviewer.get(path + "/snapshot").status_code == 404
                assert not require(reviewer.get(INBOX), 200)["items"]
            saved = snapshot(lead, path)
            stop(process)
            process = None
            process = start(db, port, ai, logs)
            restarted = snapshot(lead, path)
            assert restarted["cursor"] == saved["cursor"]
            assert feed(lead, path, saved["cursor"])["events"] == []
            registered = next(
                row
                for row in watch(lead, path, limit=100)["items"]
                if row["id"] == team_notice["id"]
            )
            assert registered["read_at"]
            if ai:
                spec = require(lead.get("/openapi.json"), 200)
                (directory / "openapi.json").write_text(json.dumps(spec, ensure_ascii=False))
            print(name, "restarted and verified", flush=True)
    finally:
        if process:
            stop(process)


def measure(directory):
    _, _, port, process = listen(directory, "measurement")
    try:
        with client(port) as lead, client(port) as peer:
            register(lead, "lead")
            register(peer, "observer")

            def edit(_, __, ___, plan):
                plan["tasks"][1]["depends_on"] = []

            path, _, tasks = materialize(lead, member=peer, change=edit)
            for task in tasks:
                decision(lead, route(path, task), "start", 1, key=task["id"]).raise_for_status()
            initial = peer.get(path + "/snapshot")
            state = require(initial, 200)
            cursor = state["cursor"]
            empty = peer.get(path + "/events", params={"after": cursor})
            assert not require(empty, 200)["events"]
            version, blocker = 2, None
            period = 2.0
            next_poll = time.monotonic() + period
            timings, page_sizes = [], []
            membership = snapshot(lead, path)["access"]["membership_id"]
            phases = (0.10, 0.50, 0.90, 1.30, 1.65)
            for index in range(20):
                write_at = next_poll - period + phases[index % len(phases)]
                time.sleep(max(0, write_at - time.monotonic()))
                expected_focus = None
                if index < 10:
                    expected_focus = tasks[index % 2]["id"]
                    focus(
                        lead, path, expected_focus, index, "measure-focus-" + str(index)
                    ).raise_for_status()
                elif blocker is None:
                    changed = require(
                        add(lead, route(path, tasks[0]), version, "Loopback fixture"), 200
                    )
                    blocker = changed["execution"]["blockers"][0]["id"]
                    version = changed["version"]
                else:
                    changed = require(resolve(lead, route(path, tasks[0]), blocker, version), 200)
                    blocker = None
                    version = changed["version"]
                responded_at = time.monotonic()
                time.sleep(max(0, next_poll - responded_at))
                response = peer.get(path + "/events", params={"after": cursor})
                event_page = require(response, 200)
                assert event_page["events"] and not event_page["has_more"]
                current = snapshot(peer, path)
                if expected_focus:
                    assert (
                        person_for(current, membership)["published_focus"]["task_id"]
                        == expected_focus
                    )
                else:
                    assert cards(current)[tasks[0]["id"]]["status"] == (
                        "blocked" if blocker else "in_progress"
                    )
                cursor = current["cursor"]
                timings.append(round((time.monotonic() - responded_at) * 1000, 2))
                page_sizes.append(len(response.content))
                next_poll += period
            measured = {
                "clients": 2,
                "tasks": len(tasks),
                "poll_interval_seconds": period,
                "measurements": len(timings),
                "median_ms": round(median(timings), 2),
                "maximum_ms": max(timings),
                "p95_nearest_rank_ms": sorted(timings)[18],
                "write_phase_seconds": phases,
                "errors": 0,
                "within_5s": sum(n <= 5000 for n in timings),
                "over_5s": sum(n > 5000 for n in timings),
                "snapshot_bytes": len(initial.content),
                "empty_page_bytes": len(empty.content),
                "median_event_page_bytes": median(page_sizes),
                "samples_ms": timings,
            }
            (directory / "measurement.json").write_text(json.dumps(measured, indent=2))
            print(measured, flush=True)
    finally:
        stop(process)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    directory = parser.parse_args().out
    directory.mkdir(parents=True, exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Producer) as server:
        background = Thread(target=server.serve_forever, daemon=True)
        background.start()
        try:
            integration(directory, server, "team-fake", ai=True)
            integration(directory, server, "team-manual")
            integration(directory, server, "solo-manual", solo=True)
        finally:
            server.shutdown()
            background.join(timeout=5)
    measure(directory)


if __name__ == "__main__":
    main()
