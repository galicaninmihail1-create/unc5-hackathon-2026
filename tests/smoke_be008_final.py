"""Measure synchronization and an atomic milestone on a 100-card loopback project."""

import argparse
import json
import socket
import time
from pathlib import Path
from statistics import median

from smoke_be007 import BOOT, start, stop
from smoke_be0082 import client
from test_auth import register
from test_execution import add, resolve, route
from test_planning import approve, content, save, setup, task, window
from test_results import move, verdict, write
from test_sync import cards, snapshot
from test_verification import prepare, proof, require

TIMING = """
import json, sqlite3, time
from backend.database.store import Database

class MeasuredConnection(sqlite3.Connection):
    acquired = None

    def execute(self, sql, *args):
        result = super().execute(sql, *args)
        if sql == "BEGIN IMMEDIATE":
            self.acquired = time.monotonic()
        return result

    def commit(self):
        super().commit()
        if self.acquired is not None:
            ended = time.monotonic()
            print(json.dumps({"write_lock_ms": (ended - self.acquired) * 1000,
                              "commit_monotonic": ended}), flush=True)
            self.acquired = None

    def rollback(self):
        super().rollback()
        self.acquired = None

def measured_connect(self):
    conn = sqlite3.connect(self.path, timeout=10, factory=MeasuredConnection)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

Database.connect = measured_connect
"""


def writes(log, start_at, finish_at):
    records = [json.loads(line) for line in log.read_text().splitlines() if line.startswith("{")]
    return [
        row["write_lock_ms"] for row in records if start_at <= row["commit_monotonic"] <= finish_at
    ]


def benchmark(directory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    timing = BOOT.replace("app = create_app(", TIMING + "\napp = create_app(")
    log = directory / "large-uvicorn.log"
    proc = start(directory / "large.sqlite3", port, False, log, boot=timing)
    try:
        with client(port) as lead:
            register(lead, "benchmark")
            path, _, req, owner, passport = setup(lead)
            data = content(owner, req)
            data["tasks"] = []
            for index in range(100):
                deps = [f"T{index - 1}"] if index not in (0, 2) else []
                if index == 3:
                    deps.append("T0")
                data["tasks"].append(
                    task(
                        f"T{index}",
                        owner,
                        req,
                        index,
                        index + 1,
                        depends_on=deps,
                        milestone_id="demo" if index == 1 else None,
                        confirmation_policy="milestone" if index == 1 else "criteria",
                    )
                )
            for index, reservation in enumerate(data["reservations"]):
                reservation["window"] = window(100 + index * 2, 102 + index * 2)
            data["milestones"][0]["due_at"] = window(109, 110)["end"]
            save(lead, path, passport, data).raise_for_status()
            require(
                approve(lead, path, accepted_risk_reason="Controlled large-plan acceptance"), 200
            )
            root, child, independent, *_ = require(lead.get(path + "/plan"), 200)["tasks"]
            url = route(path, independent)
            initial = snapshot(lead, path)
            assert len(cards(initial)) == 100
            assert sum(len(card["depends_on"]) for card in cards(initial).values()) == 99

            snapshots, empty = [], []
            for _ in range(20):
                surface = lead.get(path + "/snapshot")
                surface.raise_for_status()
                idle = lead.get(path + "/events", params={"after": initial["cursor"]})
                assert not require(idle, 200)["events"]
                snapshots.append(surface.elapsed.total_seconds() * 1000)
                empty.append(idle.elapsed.total_seconds() * 1000)

            t0 = time.monotonic()
            block = add(lead, url, 1, "Local large-plan fixture")
            t1 = time.monotonic()
            changed = require(block, 200)
            blockers = changed["execution"]["blockers"]
            assert len(blockers) == 1
            ordinary_locks = writes(log, t0, t1)
            assert len(ordinary_locks) == 1
            event_page = lead.get(path + "/events", params={"after": initial["cursor"]})
            assert require(event_page, 200)["events"]
            require(resolve(lead, url, blockers[0]["id"], 2), 200)

            task_url, result, criterion, material = prepare(lead, path, root)
            verdict(lead, result, 5, criterion, evidence=[material]).raise_for_status()
            move(lead, task_url, "complete", 6, result).raise_for_status()
            root_proof = proof(root, result, criterion, material)
            task_url, result, criterion, material = prepare(lead, path, child)
            verdict(lead, result, 5, criterion, evidence=[material]).raise_for_status()
            child_proof = proof(child, result, criterion, material)
            summary = require(lead.get(path + "/requirements/verification"), 200)
            point = path + "/plan/milestones/" + child["milestone_id"]
            definition = require(lead.get(point), 200)
            before = snapshot(lead, path)
            t0 = time.monotonic()
            composed = write(
                lead,
                point + "/confirmations",
                "large-checkpoint",
                expected_version=0,
                plan_id=child["plan_id"],
                reason="Checked fixture",
                tasks=[
                    {key: child_proof[key] for key in ("task_id", "result_id", "result_version")}
                    | {"task_version": 6}
                ],
                criteria=[
                    {
                        "item": definition["readiness_criteria"][0],
                        "method": "Checked",
                        "proof": child_proof,
                    }
                ],
                artifacts=[
                    {
                        "item": definition["expected_artifacts"][0],
                        "method": "Read",
                        "proof": child_proof,
                    }
                ],
                requirement_decisions={
                    req: {
                        "revision_id": summary["revision_id"],
                        "expected_version": 0,
                        "decision": "confirmed",
                        "method": "Compared fixture proofs",
                        "reason": "Observed the required material",
                        "proofs": [root_proof, child_proof],
                    }
                },
            )
            t1 = time.monotonic()
            require(composed, 201)
            composed_locks = writes(log, t0, t1)
            assert len(composed_locks) == 1
            after = snapshot(lead, path)
            progress = after["work"]["progress"]
            assert progress["task_completion"]["numerator"] == 2
            assert progress["task_completion"]["denominator"] == 100
            assert progress["mandatory_requirements"]["numerator"] == 1
            assert any(row["state"] == "confirmed" for row in after["work"]["milestones"])
            relevant = require(lead.get(path + "/events", params={"after": before["cursor"]}), 200)
            assert any(row["kind"] == "milestone_confirmed" for row in relevant["events"])
            move(
                lead,
                route(path, root),
                "reopen",
                7,
                path + "/results/" + root_proof["result_id"],
                reason="Recheck the linked result",
            ).raise_for_status()
            reopened = snapshot(lead, path)
            assert cards(after)[independent["id"]] == cards(reopened)[independent["id"]]
            assert reopened["work"]["progress"]["mandatory_requirements"]["numerator"] == 0
            assert reopened["work"]["milestones"][0]["state"] == "needs_review"

            output = {
                "tasks": 100,
                "edges": 99,
                "requests_per_read": 20,
                "snapshot_bytes": len(surface.content),
                "median_snapshot_ms": round(median(snapshots), 2),
                "empty_poll_bytes": len(idle.content),
                "median_empty_poll_ms": round(median(empty), 2),
                "event_page_bytes": len(event_page.content),
                "ordinary_write_http_ms": round(block.elapsed.total_seconds() * 1000, 2),
                "ordinary_write_lock_ms": round(ordinary_locks[0], 2),
                "composed_write_http_ms": round(composed.elapsed.total_seconds() * 1000, 2),
                "composed_write_lock_ms": round(composed_locks[0], 2),
            }
            (directory / "large-measurement.json").write_text(json.dumps(output, indent=2))
            print(output, flush=True)
    finally:
        stop(proc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    benchmark(out)
