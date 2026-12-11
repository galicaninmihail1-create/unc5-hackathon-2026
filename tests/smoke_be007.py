"""Run BE-007 acceptance through Uvicorn and two real loopback components.

Run from the repository root with .venv/bin/python -m pytest for unit tests,
or PYTHONPATH=. .venv/bin/python tests/smoke_be007.py --out /tmp/be007-smoke.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import httpx
from test_auth import register
from test_hako import run
from test_planning import approve, content, save, setup, task, window
from test_results import write
from test_technical import BASE, exercise_integration
from test_verification import CriticalFake, require

from backend.config import Settings
from backend.database.store import Database
from backend.services.hako_jobs import JobService
from backend.services.hako_worker import Worker

BOOT = """
import dotenv, uvicorn
from datetime import datetime, UTC
dotenv.load_dotenv = lambda *a, **k: False
from backend.main import create_app
app = create_app(planning_clock=lambda: datetime(2026, 12, 10, 6, tzinfo=UTC))
uvicorn.run(app, host="127.0.0.1", port=int(__import__('sys').argv[1]), log_level="warning")
"""


class Producer(BaseHTTPRequestHandler):
    version = 1

    def do_GET(self):
        path = "/value" if self.version == 1 else "/v2/value"
        if self.path != path:
            self.send_error(404)
            return
        data = json.dumps({"value": 12}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        return


def observe(server, consumer_version, log, *, expected=200):
    path = "/value" if consumer_version == 1 else "/v2/value"
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=5) as response:
            status = response.status
            actual = json.load(response)["value"]
    except HTTPError as error:
        status, actual = error.code, None
    assert status == expected and (actual == 12 if expected == 200 else actual is None)
    line = (
        f"producer v{Producer.version}, consumer v{consumer_version}, GET {path}: "
        f"HTTP {status}, value={actual}\n"
    )
    with log.open("a") as output:
        output.write(line)
    print(line.rstrip(), flush=True)
    return line


def start(db, port, ai_enabled, log, *, boot=BOOT):
    base = f"http://127.0.0.1:{port}"
    with log.open("a") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", boot, str(port)],
            env={
                "PATH": os.defpath,
                "DATABASE_PATH": str(db),
                "AUTH_SECURE_COOKIE": "false",
                "AI_DISABLED": str(not ai_enabled).lower(),
                "CORS_ORIGINS": base,
                "HAKO_ENABLED": str(ai_enabled).lower(),
                "GIGACHAT_FREE_QUOTA_CONFIRMED": str(ai_enabled).lower(),
                "GIGACHAT_CREDENTIALS": "",
            },
            stdout=output,
            stderr=output,
        )
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError(f"Uvicorn exited {process.returncode}, see {log}")
        try:
            if httpx.get(base + "/api/v1/health", timeout=1).status_code == 200:
                return process
        except httpx.TransportError:
            pass
        time.sleep(0.05)
    stop(process)
    raise RuntimeError("Uvicorn start timeout")


def stop(process):
    process.terminate()
    process.wait(timeout=10)


def fake_callback(db, inspect_work=None):
    settings = replace(
        Settings(database_path=str(db)),
        hako_enabled=True,
        ai_disabled=False,
        gigachat_free_quota_confirmed=True,
    )
    worker_db = Database(str(db))

    def review(lead, result, criterion, version):
        require(
            write(
                lead,
                result + "/critical-review",
                f"fake-{criterion}-{version}",
                expected_version=version,
            ),
            202,
        )
        if inspect_work:
            inspect_work("hako_queued", lead, result.split("/results/")[0])
        fake = CriticalFake()
        worker = Worker.for_local_provider(JobService(worker_db, settings), fake)
        for _ in range(10):
            assert run(worker)
            status = require(lead.get(result + "/critical-review"), 200)
            if status["state"] == "completed":
                assert len(fake.calls) == 1
                if inspect_work:
                    inspect_work("hako_needs_review", lead, result.split("/results/")[0])
                return {
                    "proposal_id": status["proposal_id"],
                    "addressed_findings": {criterion: "Observed the local exchange"},
                    "limitations": ["Fixture producer and consumer"],
                }
        raise AssertionError("Fake worker did not evaluate the critical revision")

    return review


def workflow(directory, server, name, *, ai=False, solo=False, work_state=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    db = directory / f"{name}.sqlite3"
    process = start(db, port, ai, directory / f"{name}-uvicorn.log")
    headers = {"Origin": base, "X-Hakai-CSRF": "1"}
    Producer.version = 1
    run_log = directory / f"{name}-components.log"
    observed = observe(server, 1, run_log)

    def upgrade():
        Producer.version = 2
        observe(server, 1, run_log, expected=404)
        return observe(server, 2, run_log)

    inspect_work = work_inspector(directory / f"{name}-work.ndjson", solo) if work_state else None

    try:
        with (
            httpx.Client(base_url=base, headers=headers) as lead,
            httpx.Client(base_url=base, headers=headers) as reviewer,
        ):
            accepted = exercise_integration(
                lead,
                None if solo else reviewer,
                observed=observed,
                chain=not solo,
                run_fake=fake_callback(db, inspect_work) if ai else None,
                observe_upgrade=upgrade if not solo else None,
                inspect_work=inspect_work,
            )
            path, point, contract, previous_run, *attachment = accepted
            stop(process)
            process = None
            process = start(db, port, ai, directory / f"{name}-uvicorn.log")
            history = require(lead.get(point + "/confirmations"), 200)
            assert history[0]["version"] == (1 if solo else 2)
            assert history[0]["current"] is not solo
            historical = require(lead.get(f"{path}{BASE}/revisions/{previous_run['id']}"), 200)
            assert historical["decision"]["outcome"] == "passed"
            assert historical["verification"] == "needs_review"
            assert require(lead.get(f"{path}{BASE}/revisions/{contract['id']}"), 200)["state"] == (
                "superseded"
            )
            if inspect_work:
                inspect_work("restart", lead, path)
            if attachment:
                assert lead.get(attachment[0]).content == observed.encode()
            if ai:
                spec = require(lead.get("/openapi.json"), 200)
                (directory / "openapi.json").write_text(
                    json.dumps(spec, indent=2, ensure_ascii=False) + "\n"
                )
            print(f"{name}: verified through HTTP and restart", flush=True)
    finally:
        if process:
            stop(process)


def work_inspector(log, solo):
    def inspect(stage, client, path):
        response = client.get(path + "/work-state")
        state = require(response, 200)
        assert state["scope"] == "team"
        progress = state["progress"]
        cards = state["kanban"]["cards"]
        phases = {row["id"]: row for row in state["chapters"]}
        assert len(phases) == 8 and progress["task_completion"]["task_count"] == len(cards)
        for card in cards:
            detail = require(client.get(path + "/plan/tasks/" + card["id"]), 200)
            assert card["status"] == detail["status"]
            assert card["work_status"] == detail["execution"]["work_status"]
            assert card["id"] in phases[card["phase"]]["task_ids"]
            assert card["id"] in state["kanban"]["columns"][card["status"]]
        if stage == "before_plan":
            assert not cards and phases["planning"]["state"] == "available"
        if stage == "approved":
            assert phases["planning"]["state"] == "completed"
            assert progress["mandatory_requirements"]["numerator"] == 0
        if stage in {"two_blockers", "one_blocker"}:
            blocked = [
                card
                for card in cards
                if card["status"] == "blocked" and card["work_status"] == "in_progress"
            ]
            assert len(blocked) == 1
            assert len(blocked[0]["blockers"]) == (2 if stage == "two_blockers" else 1)
        if stage == "ordinary_complete":
            assert progress["task_completion"]["confirmed_count"] == 1
            assert progress["mandatory_requirements"]["numerator"] == 0
        if stage == "critical_started" and not solo:
            assert {"development", "testing"} <= set(state["world"]["active_chapter_ids"])
            current = next(
                card
                for card in cards
                if card["phase"] == "testing" and card["status"] == "in_progress"
            )
            with_focus = require(
                client.get(path + "/work-state", params={"focus_task_id": current["id"]}), 200
            )
            assert any(
                participant["primary_task_id"] == current["id"]
                and participant["focus_source"] == "selected"
                for participant in with_focus["world"]["participants"]
            )
            assert with_focus["progress"] == progress and with_focus["kanban"] == state["kanban"]
        if stage in {"hako_queued", "hako_needs_review"}:
            status = "queued" if stage == "hako_queued" else "needs_review"
            assert any(
                row["operation"] == "result_review" and row["state"] == status
                for row in state["world"]["hako_activity"]
            )
            assert progress["critical_readiness"]["numerator"] == 0
        if stage in {"confirmed", "candidate", "restored"} or stage == "restart" and not solo:
            assert progress["mandatory_requirements"]["percent"] == 100
            assert progress["critical_readiness"]["percent"] == 100
            assert progress["defense_readiness"]["percent"] < 100
        if stage in {"stale", "reopened"} or stage == "restart" and solo:
            assert progress["mandatory_requirements"]["numerator"] == 0
            assert progress["critical_readiness"]["numerator"] == 0
            if stage != "reopened":
                assert progress["task_completion"]["stale_done_count"] == 1
            if not solo:
                assert any(
                    card["phase"] == "testing" and card["status"] == "in_progress" for card in cards
                )
        if solo:
            assert len(state["world"]["participants"]) == 1
        if (
            stage in {"before_plan", "confirmed", "restart"}
            and state["world"]["hako_availability"] == "unavailable"
        ):
            assert all(
                row["operation"] != "result_review"
                and row["state"] not in {"queued", "running", "needs_review"}
                for row in state["world"]["hako_activity"]
            )
        with log.open("a") as out:
            print(
                json.dumps(
                    {
                        "stage": stage,
                        "status": response.status_code,
                        "cards": len(cards),
                        "progress": {name: metric["percent"] for name, metric in progress.items()},
                        "elapsed_ms": round(response.elapsed.total_seconds() * 1000, 2),
                    }
                ),
                file=out,
            )

    return inspect


def measure_work_state(directory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = start(directory / "max-plan.sqlite3", port, False, directory / "max-plan-uvicorn.log")
    base = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(base_url=base, headers={"Origin": base, "X-Hakai-CSRF": "1"}) as lead:
            register(lead, "benchmark")
            path, _, req, owner, passport = setup(lead)
            plan = content(owner, req)
            plan["tasks"] = [
                task(
                    f"T{index}",
                    owner,
                    req,
                    index,
                    index + 1,
                    depends_on=[f"T{index - 1}"] if index else [],
                    milestone_id="demo" if index == 99 else None,
                )
                for index in range(100)
            ]
            plan["milestones"][0]["due_at"] = window(109, 110)["end"]
            for index, reservation in enumerate(plan["reservations"]):
                reservation["window"] = window(100 + index * 2, 102 + index * 2)
            save(lead, path, passport, plan).raise_for_status()
            require(approve(lead, path, accepted_risk_reason="Controlled benchmark"), 200)
            require(lead.get(path + "/work-state"), 200)
            elapsed = []
            for _ in range(20):
                response = lead.get(path + "/work-state")
                state = require(response, 200)
                cards = state["kanban"]["cards"]
                assert len(cards) == 100
                assert len(state["kanban"]["columns"]["blocked"]) == 99
                elapsed.append(response.elapsed.total_seconds() * 1000)
            report = {
                "task_count": len(cards),
                "edges": 99,
                "requests": len(elapsed),
                "response_bytes": len(response.content),
                "median_ms": round(median(elapsed), 2),
                "max_ms": round(max(elapsed), 2),
            }
            print("Work state:", report, flush=True)
            (directory / "work-benchmark.json").write_text(json.dumps(report, indent=2) + "\n")
    finally:
        stop(process)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--work-state", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Producer) as server:
        background = Thread(target=server.serve_forever, daemon=True)
        background.start()
        try:
            workflow(args.out, server, "team-fake", ai=True, work_state=args.work_state)
            workflow(args.out, server, "team-manual", work_state=args.work_state)
            workflow(args.out, server, "solo-manual", solo=True, work_state=args.work_state)
            if args.work_state:
                measure_work_state(args.out)
        finally:
            server.shutdown()
            background.join(timeout=5)


if __name__ == "__main__":
    main()
