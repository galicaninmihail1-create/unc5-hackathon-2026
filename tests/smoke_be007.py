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
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import httpx
from test_hako import run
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


def start(db, port, ai_enabled, log):
    base = f"http://127.0.0.1:{port}"
    with log.open("a") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", BOOT, str(port)],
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


def fake_callback(db):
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
        fake = CriticalFake()
        worker = Worker(JobService(worker_db, settings), fake)
        for _ in range(10):
            assert run(worker)
            status = require(lead.get(result + "/critical-review"), 200)
            if status["state"] == "completed":
                assert len(fake.calls) == 1
                return {
                    "proposal_id": status["proposal_id"],
                    "addressed_findings": {criterion: "Observed the local exchange"},
                    "limitations": ["Fixture producer and consumer"],
                }
        raise AssertionError("Fake worker did not evaluate the critical revision")

    return review


def workflow(directory, server, name, *, ai=False, solo=False):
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
                run_fake=fake_callback(db) if ai else None,
                observe_upgrade=upgrade if not solo else None,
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", 0), Producer) as server:
        background = Thread(target=server.serve_forever, daemon=True)
        background.start()
        try:
            workflow(args.out, server, "team-fake", ai=True)
            workflow(args.out, server, "team-manual")
            workflow(args.out, server, "solo-manual", solo=True)
        finally:
            server.shutdown()
            background.join(timeout=5)


if __name__ == "__main__":
    main()
