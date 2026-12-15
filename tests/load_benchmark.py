"""Reproducible offline load benchmark for the hakai. backend.

Exercises variable team sizes (1/6/20/50), plans up to 100 tasks, concurrent
writes, continuous HTTP polling (default 2.0s comparable to BE-008 Final),
background fake Hako worker contention, exact event-delivery tracking under
load and at rest, SQLite lock/error diagnostics and post-run integrity checks.

Usage (from repository root, on Linux/macOS or Windows after AUD-006):
    PYTHONPATH=. python tests/load_benchmark.py --out /tmp/hakai-load --wal
    PYTHONPATH=. python tests/load_benchmark.py --out /tmp/hakai-load --wal --include-50
    PYTHONPATH=. python tests/load_benchmark.py --out /tmp/hakai-load --mode testclient
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

import httpx

CSRF = {"X-Hakai-CSRF": "1"}
PASSWORD = "load-benchmark-password-123"
CASE_PREFIX = "Deliver a README."
RETAINED_EVENTS_LIMIT = 1000
FORBIDDEN_AI_ENV_KEYS = (
    "GIGACHAT_CREDENTIALS",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
)
EXPECTED_CONFLICT_CODES = frozenset(
    {
        "add_blocker:409:version_conflict",
        "resolve_blocker:409:version_conflict",
        "put_work_focus:409:version_conflict",
        "put_avatar:409:version_conflict",
    }
)
REQUIRED_SUCCESS_OPS = (
    "snapshot_baseline",
    "poll_empty_baseline",
    "put_work_focus",
    "add_blocker",
    "resolve_blocker",
    "poll_events",
)

BOOT_UVICORN = """
import os
import sys
import dotenv
import uvicorn

dotenv.load_dotenv = lambda *a, **k: False
for _k in ("GIGACHAT_CREDENTIALS", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
    os.environ[_k] = ""

from backend.ai import provider as _ai_provider

class _ForbiddenProvider:
    def __init__(self, *args, **kwargs):
        pass
    async def analyze_case(self, *args, **kwargs):
        raise RuntimeError("Real AI provider call is forbidden in offline load benchmark")
    async def analyze_launch(self, *args, **kwargs):
        raise RuntimeError("Real AI provider call is forbidden in offline load benchmark")

_ai_provider.GigaChatProvider = _ForbiddenProvider

from backend.main import create_app

app = create_app()
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    team_size: int
    task_count: int
    writers: int
    pollers: int
    ops_per_writer: int
    worker_jobs: int


DEFAULT_SCENARIOS = (
    ScenarioSpec("solo-100-chain", 1, 100, writers=1, pollers=2, ops_per_writer=12, worker_jobs=3),
    ScenarioSpec("team-2-tasks-20", 2, 20, writers=2, pollers=2, ops_per_writer=10, worker_jobs=3),
    ScenarioSpec("team-6-tasks-60", 6, 60, writers=4, pollers=3, ops_per_writer=10, worker_jobs=4),
    ScenarioSpec(
        "team-20-tasks-100", 20, 100, writers=6, pollers=4, ops_per_writer=8, worker_jobs=4
    ),
)
LARGE_SCENARIO = ScenarioSpec(
    "team-50-tasks-100", 50, 100, writers=8, pollers=4, ops_per_writer=6, worker_jobs=4
)


def _percentile(ordered: list[float], pct: float) -> float:
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, int(round(pct * (len(ordered) - 1)))))
    return ordered[idx]


@dataclass
class LatencyCollector:
    samples_ms: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    statuses: dict[str, Counter[int]] = field(default_factory=lambda: defaultdict(Counter))
    error_codes: Counter[str] = field(default_factory=Counter)
    transport_errors: Counter[str] = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record_raw(
        self, op: str, elapsed_ms: float, status_code: int, error_code: str | None = None
    ) -> None:
        with self._lock:
            self.samples_ms[op].append(round(elapsed_ms, 2))
            self.statuses[op][status_code] += 1
            if status_code >= 400:
                code = error_code or f"http_{status_code}"
                self.error_codes[f"{op}:{status_code}:{code}"] += 1

    def record(self, op: str, elapsed_ms: float, response: httpx.Response) -> None:
        code = None
        if response.status_code >= 400:
            try:
                body = response.json()
                if isinstance(body, dict) and isinstance(body.get("error"), dict):
                    code = str(body["error"].get("code") or "unknown")
            except ValueError:
                code = f"http_{response.status_code}"
        self.record_raw(op, elapsed_ms, response.status_code, code)

    def record_transport_error(self, op: str, exc: Exception) -> None:
        with self._lock:
            self.transport_errors[f"{op}:{type(exc).__name__}"] += 1

    def summary(self, duration_seconds: float | None = None) -> dict[str, Any]:
        ops: dict[str, Any] = {}
        total_requests = 0
        total_success = 0
        total_4xx = 0
        total_5xx = 0
        for op, values in sorted(self.samples_ms.items()):
            ordered = sorted(values)
            op_statuses = self.statuses[op]
            ok_cnt = sum(cnt for st, cnt in op_statuses.items() if 200 <= st < 400)
            c4 = sum(cnt for st, cnt in op_statuses.items() if 400 <= st < 500)
            c5 = sum(cnt for st, cnt in op_statuses.items() if st >= 500)
            total_requests += len(ordered)
            total_success += ok_cnt
            total_4xx += c4
            total_5xx += c5
            ops[op] = {
                "count": len(ordered),
                "success_count": ok_cnt,
                "p50_ms": round(median(ordered), 2),
                "p95_ms": _percentile(ordered, 0.95),
                "p99_ms": _percentile(ordered, 0.99),
                "max_ms": ordered[-1],
                "statuses": dict(sorted(op_statuses.items())),
            }

        expected_conflicts = {
            key: cnt
            for key, cnt in sorted(self.error_codes.items())
            if key in EXPECTED_CONFLICT_CODES
        }
        unexpected_4xx = {
            key: cnt
            for key, cnt in sorted(self.error_codes.items())
            if ":4" in key and key not in EXPECTED_CONFLICT_CODES
        }
        sqlite_503 = sum(
            cnt for key, cnt in self.error_codes.items() if ":503:database_unavailable" in key
        )
        transport_total = sum(self.transport_errors.values())
        total_attempts = total_requests + transport_total
        unexpected_error_total = sum(unexpected_4xx.values()) + total_5xx + transport_total
        error_rate = round(unexpected_error_total / total_attempts, 6) if total_attempts else 0.0
        throughput = (
            round(total_success / duration_seconds, 2)
            if duration_seconds and duration_seconds > 0
            else None
        )
        return {
            "total_requests": total_requests,
            "total_success": total_success,
            "throughput_ops_s": throughput,
            "error_rate": error_rate,
            "sqlite_busy_503": sqlite_503,
            "total_4xx": total_4xx,
            "total_5xx": total_5xx,
            "expected_conflicts": expected_conflicts,
            "unexpected_4xx": unexpected_4xx,
            "error_codes": dict(sorted(self.error_codes.items())),
            "transport_errors": dict(sorted(self.transport_errors.items())),
            "operations": ops,
        }


def sanitize_offline_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal subprocess env guaranteed free of real AI credentials."""
    source = os.environ if base_env is None else base_env
    env: dict[str, str] = {
        "AI_DISABLED": "false",
        "HAKO_ENABLED": "true",
        "GIGACHAT_FREE_QUOTA_CONFIRMED": "true",
        "HAKO_DAILY_REQUESTS": "500",
        "HAKO_QUEUE_LIMIT": "200",
        "PYTHONIOENCODING": "utf-8",
    }
    for key in FORBIDDEN_AI_ENV_KEYS:
        env[key] = ""
    if sys.platform == "win32":
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if value := source.get(key):
                env[key] = value
    else:
        env["PATH"] = source.get("PATH", os.defpath)
    return env


def prepare_isolated_run_dir(base_out_dir: Path | None) -> Path:
    """Create a unique per-run subdirectory so existing DB files are never touched."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    suffix = secrets.token_hex(4)
    if base_out_dir is None:
        return Path(tempfile.mkdtemp(prefix=f"hakai-load-{stamp}-{suffix}-"))
    base_out_dir.mkdir(parents=True, exist_ok=True)
    run_dir = base_out_dir / f"run-{stamp}-{suffix}"
    run_dir.mkdir(parents=False, exist_ok=False)
    return run_dir


def compute_storage_bytes(db_path: Path) -> dict[str, int]:
    """Return SQLite storage size including -wal and -shm sidecar files."""
    db_size = db_path.stat().st_size if db_path.exists() else 0
    wal_path = Path(str(db_path) + "-wal")
    shm_path = Path(str(db_path) + "-shm")
    wal_size = wal_path.stat().st_size if wal_path.exists() else 0
    shm_size = shm_path.stat().st_size if shm_path.exists() else 0
    return {
        "db_bytes": db_size,
        "wal_bytes": wal_size,
        "shm_bytes": shm_size,
        "total_storage_bytes": db_size + wal_size + shm_size,
    }


def evaluate_scenario_verdict(result: dict[str, Any]) -> dict[str, Any]:
    """Compute strict PASS/FAIL verdict preventing false positives (LOAD-002/003/005/007)."""
    reasons: list[str] = []
    metrics = result.get("metrics", {})
    integrity = result.get("integrity", {})

    if not integrity.get("ok"):
        reasons.append("database_integrity_failed")
    req_mode = str(result.get("requested_journal_mode", "")).lower()
    act_mode = str(integrity.get("journal_mode", "")).lower()
    if req_mode and act_mode and req_mode != act_mode:
        reasons.append(f"journal_mode_mismatch:{req_mode}!={act_mode}")

    if metrics.get("total_5xx", 0) > 0:
        reasons.append(f"server_5xx:{metrics['total_5xx']}")
    if metrics.get("transport_errors"):
        reasons.append(f"transport_errors:{sum(metrics['transport_errors'].values())}")
    if metrics.get("unexpected_4xx"):
        reasons.append(f"unexpected_4xx:{sum(metrics['unexpected_4xx'].values())}")
    if result.get("execution_errors"):
        reasons.append(f"execution_errors:{len(result['execution_errors'])}")
    if result.get("fake_worker_errors"):
        reasons.append(f"fake_worker_errors:{len(result['fake_worker_errors'])}")

    ops = metrics.get("operations", {})
    for op in REQUIRED_SUCCESS_OPS:
        if ops.get(op, {}).get("success_count", 0) <= 0:
            reasons.append(f"missing_required_op:{op}")

    expected_jobs = int(result.get("expected_worker_jobs", 0))
    if expected_jobs > 0:
        succeeded_jobs = int(integrity.get("ai_job_states", {}).get("succeeded", 0))
        proposals = int(integrity.get("table_counts", {}).get("ai_proposals", 0))
        if int(result.get("fake_worker_calls", 0)) <= 0 or succeeded_jobs <= 0 or proposals <= 0:
            reasons.append("worker_did_no_useful_work")

    for key in ("visibility_under_load", "visibility_at_rest"):
        vis = result.get(key)
        if not vis or vis.get("samples", 0) <= 0:
            reasons.append(f"missing_visibility_samples:{key}")
        else:
            if vis.get("missed", 0) > 0:
                reasons.append(f"visibility_missed:{key}:{vis['missed']}")
            if vis.get("over_5s", 0) > 0:
                reasons.append(f"visibility_over_5s:{key}:{vis['over_5s']}")

    return {"ok": len(reasons) == 0, "reasons": reasons}


def _subprocess_env(db_path: Path, base_url: str) -> dict[str, str]:
    env = sanitize_offline_env()
    env.update(
        {
            "DATABASE_PATH": str(db_path),
            "AUTH_SECURE_COOKIE": "false",
            "CORS_ORIGINS": base_url,
        }
    )
    return env


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_uvicorn(db_path: Path, port: int, log_path: Path) -> subprocess.Popen[str]:
    base_url = f"http://127.0.0.1:{port}"
    with log_path.open("a", encoding="utf-8") as output:
        process = subprocess.Popen(
            [sys.executable, "-c", BOOT_UVICORN, str(port)],
            env=_subprocess_env(db_path, base_url),
            stdout=output,
            stderr=output,
            text=True,
        )
    for _ in range(120):
        if process.poll() is not None:
            raise RuntimeError(f"Uvicorn exited with code {process.returncode}; see {log_path}")
        try:
            if httpx.get(base_url + "/api/v1/health", timeout=1.0).status_code == 200:
                return process
        except httpx.TransportError:
            pass
        time.sleep(0.05)
    _stop_uvicorn(process)
    raise RuntimeError(f"Uvicorn startup timeout; see {log_path}")


def _stop_uvicorn(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _clear_setup_register_throttle(db_path: Path) -> None:
    """Reset loopback IP registration bucket ONLY during synthetic fixture seeding."""
    with closing(sqlite3.connect(str(db_path), timeout=10)) as conn, conn:
        conn.execute("DELETE FROM auth_attempts")


def _configure_journal_mode(db_path: Path, mode: str) -> str:
    with closing(sqlite3.connect(str(db_path), timeout=10)) as conn:
        return str(conn.execute(f"PRAGMA journal_mode={mode.upper()}").fetchone()[0]).lower()


def _timed(
    collector: LatencyCollector, op: str, fn: Any, *args: Any, **kwargs: Any
) -> httpx.Response | None:
    start = time.perf_counter()
    try:
        response = fn(*args, **kwargs)
    except Exception as exc:
        collector.record_transport_error(op, exc)
        return None
    collector.record(op, (time.perf_counter() - start) * 1000.0, response)
    return response


def _check_integrity(db_path: Path) -> dict[str, Any]:
    with closing(sqlite3.connect(str(db_path), timeout=10)) as conn:
        quick = conn.execute("PRAGMA quick_check").fetchone()[0]
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        user_version = conn.execute("PRAGMA user_version").fetchone()[0]
        pending_markers = conn.execute("SELECT count(*) FROM sync_pending").fetchone()[0]
        max_channel_events = conn.execute(
            "SELECT coalesce(max(cnt), 0) FROM "
            "(SELECT count(*) AS cnt FROM sync_events GROUP BY project_id, channel)"
        ).fetchone()[0]
        dup_positions = conn.execute(
            "SELECT count(*) FROM ("
            "SELECT project_id, channel, position FROM sync_events "
            "GROUP BY project_id, channel, position HAVING count(*) > 1)"
        ).fetchone()[0]
        counts = {
            table: conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            for table in (
                "users",
                "project_memberships",
                "tasks",
                "sync_events",
                "notifications",
                "notification_sources",
                "membership_events",
                "task_execution_requests",
                "ai_jobs",
                "ai_proposals",
                "ai_usage",
            )
        }
        job_states = dict(
            conn.execute("SELECT state, count(*) FROM ai_jobs GROUP BY state").fetchall()
        )
    storage = compute_storage_bytes(db_path)
    return {
        "quick_check_ok": quick == "ok",
        "foreign_key_errors": len(fk_errors),
        "journal_mode": journal_mode,
        "user_version": user_version,
        "dangling_sync_pending": pending_markers,
        "max_retained_channel_events": max_channel_events,
        "retention_limit_respected": max_channel_events <= RETAINED_EVENTS_LIMIT,
        "duplicate_channel_positions": dup_positions,
        **storage,
        "table_counts": counts,
        "ai_job_states": job_states,
        "ok": (
            quick == "ok"
            and len(fk_errors) == 0
            and pending_markers == 0
            and max_channel_events <= RETAINED_EVENTS_LIMIT
            and dup_positions == 0
        ),
    }


def _client_factory(mode: str, base_url: str, app: Any):
    headers = {"Origin": base_url, **CSRF}
    if mode == "uvicorn":
        return lambda: httpx.Client(base_url=base_url, headers=headers, timeout=30.0)
    from fastapi.testclient import TestClient

    return lambda: TestClient(app, base_url=base_url, headers=headers)


def _wait_for_exact_blocker_delivery(
    observer: Any,
    path: str,
    cursor: str,
    *,
    task_id: str,
    expected_version: int,
    blocker_id: str,
    poll_interval: float,
    timeout_s: float = 6.0,
) -> tuple[float | None, str]:
    """Poll until the exact (plan_task_blocker_added, task_id, expected_version) is visible."""
    started = time.perf_counter()
    deadline = started + timeout_s
    cur = cursor
    while time.perf_counter() < deadline:
        ev_resp = observer.get(path + "/events", params={"after": cur})
        if ev_resp.status_code == 200:
            page = ev_resp.json()
            if page.get("resync_required"):
                snap = observer.get(path + "/snapshot")
                if snap.status_code == 200:
                    snap_body = snap.json()
                    cur = snap_body["cursor"]
                    cards = {c["id"]: c for c in snap_body["work"]["kanban"]["cards"]}
                    card = cards.get(task_id)
                    if card and any(b["id"] == blocker_id for b in card.get("blockers", [])):
                        return round((time.perf_counter() - started) * 1000.0, 2), cur
            else:
                if page.get("cursor"):
                    cur = page["cursor"]
                matched = any(
                    e.get("kind") == "plan_task_blocker_added"
                    and e.get("object_id") == task_id
                    and e.get("object_version") == expected_version
                    for e in page.get("events", [])
                )
                if matched:
                    snap = observer.get(path + "/snapshot")
                    if snap.status_code == 200:
                        snap_body = snap.json()
                        cur = snap_body["cursor"]
                        cards = {c["id"]: c for c in snap_body["work"]["kanban"]["cards"]}
                        card = cards.get(task_id)
                        if card and any(b["id"] == blocker_id for b in card.get("blockers", [])):
                            return round((time.perf_counter() - started) * 1000.0, 2), cur
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))
    return None, cur


def _summarize_visibility(samples_ms: list[float], missed: int) -> dict[str, Any]:
    ordered = sorted(samples_ms)
    return {
        "samples": len(ordered) + missed,
        "delivered": len(ordered),
        "missed": missed,
        "p50_ms": round(median(ordered), 2) if ordered else None,
        "p95_ms": _percentile(ordered, 0.95) if ordered else None,
        "max_ms": ordered[-1] if ordered else None,
        "within_5s": sum(v <= 5000.0 for v in ordered),
        "over_5s": sum(v > 5000.0 for v in ordered),
    }


def _seed_project(
    spec: ScenarioSpec,
    db_path: Path,
    make_client: Any,
) -> dict[str, Any]:
    """Create team, approve launch stages and materialize a valid working plan."""
    begin = datetime.now(UTC) + timedelta(minutes=10)

    def m_iso(minutes: int) -> str:
        return (begin + timedelta(minutes=minutes)).isoformat()

    def window(start: int, end: int) -> dict[str, str]:
        return {"start": m_iso(start), "end": m_iso(end)}

    event = {
        "team_name": f"LoadTeam-{spec.team_size}",
        "event_name": "LoadHackathon",
        "expected_participants": spec.team_size,
        "starts_at": m_iso(0),
        "submission_deadline": m_iso(1440),
        "defense_at": m_iso(1560),
        "timezone": "UTC",
        "constraints": "Synthetic load test",
    }
    skills = {
        "hackathon_experience": "intermediate",
        "technical_level": "intermediate",
        "ai_experience": "beginner",
        "preferred_directions": ["backend"],
        "availability": [window(0, 1440)],
    }

    clients: list[Any] = []
    setup_notes: list[str] = []
    lead = make_client()
    lead.__enter__()
    clients.append(lead)
    lead.post(
        "/api/v1/auth/register",
        json={"username": "lead_0", "password": PASSWORD, "display_name": "Lead 0"},
    ).raise_for_status()
    proj = lead.post("/api/v1/projects", json={"name": spec.name, "event": event})
    proj.raise_for_status()
    project_id = proj.json()["id"]
    path = f"/api/v1/projects/{project_id}"
    lead.put(path + "/skills/me", json={"expected_version": 0, "data": skills}).raise_for_status()

    if spec.team_size > 1:
        inv = lead.post(
            path + "/invitations",
            json={"role": "member", "max_uses": spec.team_size - 1},
        )
        inv.raise_for_status()
        token = inv.json()["token"]
        for idx in range(1, spec.team_size):
            if idx % 15 == 0:
                _clear_setup_register_throttle(db_path)
                if "cleared_loopback_register_throttle_for_seeding" not in setup_notes:
                    setup_notes.append("cleared_loopback_register_throttle_for_seeding")
            member = make_client()
            member.__enter__()
            clients.append(member)
            member.post(
                "/api/v1/auth/register",
                json={
                    "username": f"member_{idx}",
                    "password": PASSWORD,
                    "display_name": f"Member {idx}",
                },
            ).raise_for_status()
            pending = member.post("/api/v1/invitations/accept", json={"token": token})
            pending.raise_for_status()
            lead.patch(
                f"{path}/members/{pending.json()['id']}", json={"action": "approve"}
            ).raise_for_status()
            member.put(
                path + "/skills/me", json={"expected_version": 0, "data": skills}
            ).raise_for_status()

    case = lead.post(
        path + "/case/manual",
        json={"expected_version": 0, "text": f"{CASE_PREFIX} Benchmark seed."},
    )
    case.raise_for_status()
    case_data = case.json()

    req_item = {
        "description": "Deliver a README",
        "category": "deliverable",
        "origin": "organizer",
        "mandatory": True,
        "review_status": "confirmed",
        "source": {
            "case_version_id": case_data["id"],
            "quote": CASE_PREFIX,
            "start": 0,
            "end": len(CASE_PREFIX),
        },
    }
    lead.put(
        path + "/requirements/draft",
        json={"case_version_id": case_data["id"], "expected_version": 0, "items": [req_item]},
    ).raise_for_status()
    req_approved = lead.post(
        path + "/requirements/approve",
        headers={"Idempotency-Key": "seed-req"},
        json={"case_version_id": case_data["id"], "expected_version": 1, "reason": "Seed"},
    )
    req_approved.raise_for_status()
    req_id = req_approved.json()["items"][0]["id"]

    lobby = lead.get(path + "/lobby").json()
    lead.post(
        path + "/lobby/confirm-team",
        json={"expected_version": lobby["lobby_version"], "reason": "Seed"},
    ).raise_for_status()

    members = lead.get(path + "/members").json()
    by_user = {m["display_name"]: m["id"] for m in members}
    ordered_member_ids = [by_user["Lead 0"]] + [
        by_user[f"Member {i}"] for i in range(1, spec.team_size)
    ]

    assignments = [
        {
            "membership_id": mid,
            "primary": "Backend",
            "responsibilities": ["Implement"],
            "deliverables": ["Module"],
            "requirement_ids": [req_id],
            "rationale": "Seed",
            "evidence_fields": ["preferred_directions"],
        }
        for mid in ordered_member_ids
    ]
    lead.put(
        path + "/working-roles/draft",
        json={"expected_version": 0, "phase": "preliminary", "assignments": assignments},
    ).raise_for_status()
    lead.post(
        path + "/working-roles/approve",
        headers={"Idempotency-Key": "seed-roles-1"},
        json={"expected_version": 1, "reason": "Seed"},
    ).raise_for_status()

    concept = {
        "name": "LoadApp",
        "idea": "Coordinate work",
        "problem": "Coordination",
        "audience": "Teams",
        "solution": "Workspace",
        "value": "Clarity",
        "scenario": "Execute tasks",
        "mvp": [{"name": "Core", "requirement_ids": [req_id], "verification": "Check"}],
        "coverage": [{"requirement_id": req_id, "approach": "Deliver", "verification": "Check"}],
        "complexity": "low",
        "time_rationale": "Fits window",
        "critique": "Synthetic",
    }
    c_draft = lead.put(
        path + "/concepts", json={"expected_version": 0, "concepts": [concept]}
    ).json()
    cid = c_draft["data"]["concepts"][0]["id"]
    lead.post(
        f"{path}/concepts/{cid}/select",
        headers={"Idempotency-Key": "seed-concept"},
        json={"expected_version": 1, "reason": "Seed"},
    ).raise_for_status()
    lead.post(
        path + "/working-roles/reconfirm",
        headers={"Idempotency-Key": "seed-roles-2"},
        json={"expected_version": 2, "reason": "Seed"},
    ).raise_for_status()
    lead.put(
        path + "/passport/draft",
        json={
            "expected_version": 0,
            "delivery_format": "Repository",
            "success_criteria": [{"requirement_id": req_id, "check": "Verify"}],
        },
    ).raise_for_status()
    passport = lead.post(
        path + "/passport/approve",
        headers={"Idempotency-Key": "seed-passport"},
        json={"expected_version": 1, "reason": "Seed"},
    ).json()

    # Reserve 1 extra independent root task for the dedicated visibility probe under load.
    roots = min(spec.writers + 1, spec.task_count)
    tasks_spec = []
    for i in range(spec.task_count):
        assignee = ordered_member_ids[i % len(ordered_member_ids)]
        deps = [] if i < roots else [f"T{i - 1}"]
        tasks_spec.append(
            {
                "local_id": f"T{i}",
                "title": f"Load task {i:03d}",
                "description": "Synthetic load work item",
                "goal": "Measure backend latency",
                "direction": "Backend",
                "phase": "development",
                "assignee_membership_id": assignee,
                "estimate_minutes": 5,
                "work_intervals": [window(i * 5, (i + 1) * 5)],
                "deadline": m_iso((i + 1) * 5),
                "depends_on": deps,
                "expected_result": f"Artifact {i:03d}",
                "acceptance_criteria": ["Verified"],
                "requirement_ids": [req_id],
                "verification_method": "Manual check",
                "confirmation_policy": "self",
                "priority": "medium",
            }
        )
    res_base = spec.task_count * 5 + 10
    reservations = [
        {
            "kind": kind,
            "membership_id": ordered_member_ids[0],
            "window": window(res_base + idx * 10, res_base + (idx + 1) * 10),
            "reason": kind,
        }
        for idx, kind in enumerate(
            ("integration", "testing", "submission", "demo_preparation", "contingency")
        )
    ]
    lead.put(
        path + "/plan/draft",
        json={
            "expected_version": 0,
            "passport_id": passport["id"],
            "reason": "Seed plan",
            "plan": {"tasks": tasks_spec, "reservations": reservations, "milestones": []},
        },
    ).raise_for_status()
    lead.post(
        path + "/plan/approve",
        headers={"Idempotency-Key": "seed-plan"},
        json={"expected_version": 1, "reason": "Seed", "accepted_risk_reason": "Load test"},
    ).raise_for_status()

    tasks = lead.get(path + "/plan").json()["tasks"]
    started_tasks = []
    for idx in range(roots):
        t = tasks[idx]
        owner_client = clients[idx % len(clients)]
        r = owner_client.post(
            f"{path}/plan/tasks/{t['id']}/transitions",
            headers={"Idempotency-Key": f"seed-start-{idx}"},
            json={"expected_version": 1, "action": "start"},
        )
        r.raise_for_status()
        started_tasks.append((idx % len(clients), r.json()))

    probe_task = started_tasks[-1] if len(started_tasks) > spec.writers else started_tasks[0]
    writer_tasks = started_tasks[: spec.writers]
    return {
        "clients": clients,
        "path": path,
        "tasks": tasks,
        "writer_tasks": writer_tasks,
        "probe_task": probe_task,
        "setup_notes": setup_notes,
        "case_version": 1,
    }


def _make_fake_provider(delay_seconds: float = 0.02) -> Any:
    from backend.ai.case_analysis import AnalysisReply

    class FakeCaseProvider:
        def __init__(self) -> None:
            self.calls = 0

        async def analyze_case(self, context: str, repair_code: str | None) -> AnalysisReply:
            self.calls += 1
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)
            payload = {
                "summary": "Synthetic load-test analysis",
                "goals": ["Verify worker concurrency"],
                "audience": None,
                "competencies": ["Backend"],
                "risks": [],
                "recommendations": [],
                "items": [
                    {
                        "description": "Deliver a README",
                        "category": "deliverable",
                        "origin": "organizer",
                        "mandatory": True,
                        "source": {"quote": CASE_PREFIX, "start": 0, "end": len(CASE_PREFIX)},
                    }
                ],
            }
            return AnalysisReply(json.dumps(payload, ensure_ascii=False), 24, 12, 36)

        async def analyze_launch(
            self, operation: str, context: str, repair_code: str | None
        ) -> AnalysisReply:
            raise RuntimeError(f"Unexpected launch operation in load benchmark: {operation}")

    return FakeCaseProvider()


def _run_scenario(
    spec: ScenarioSpec,
    mode: str,
    use_wal: bool,
    poll_interval: float,
    run_dir: Path,
) -> dict[str, Any]:
    import dotenv

    from backend.ai import provider as ai_provider
    from backend.config import Settings
    from backend.database.store import Database
    from backend.services.hako_jobs import JobService
    from backend.services.hako_worker import Worker

    # LOAD-004: guarantee offline safety in-process as well.
    dotenv.load_dotenv = lambda *a, **k: False
    for key in FORBIDDEN_AI_ENV_KEYS:
        os.environ[key] = ""

    class _ForbiddenProvider:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def analyze_case(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("Real AI provider call is forbidden in offline load benchmark")

        async def analyze_launch(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("Real AI provider call is forbidden in offline load benchmark")

    ai_provider.GigaChatProvider = _ForbiddenProvider  # type: ignore[misc]

    db_path = run_dir / f"{spec.name}.sqlite3"
    if db_path.exists():
        raise RuntimeError(f"Refusing to overwrite existing database file: {db_path}")
    log_path = run_dir / f"{spec.name}-uvicorn.log"
    requested_journal = "wal" if use_wal else "delete"

    process: subprocess.Popen[str] | None = None
    app: Any = None
    if mode == "uvicorn":
        port = _free_port()
        base_url = f"http://127.0.0.1:{port}"
        process = _start_uvicorn(db_path, port, log_path)
    else:
        from backend.main import create_app

        base_url = "https://testserver"
        app = create_app(
            Settings(
                database_path=str(db_path),
                cors_origins=(base_url,),
                ai_disabled=False,
                hako_enabled=True,
                gigachat_free_quota_confirmed=True,
                hako_daily_requests=500,
                hako_queue_limit=200,
            )
        )

    configured_journal = _configure_journal_mode(db_path, requested_journal)
    collector = LatencyCollector()
    make_client = _client_factory(mode, base_url, app)
    seeded: dict[str, Any] = {}
    execution_errors: list[str] = []
    worker_errors: list[str] = []
    worker_runs = 0
    vis_load_samples: list[float] = []
    vis_load_missed = 0
    vis_rest_samples: list[float] = []
    vis_rest_missed = 0
    stop_event = threading.Event()
    worker_thread: threading.Thread | None = None

    try:
        seed_start = time.perf_counter()
        seeded = _seed_project(spec, db_path, make_client)
        seed_seconds = round(time.perf_counter() - seed_start, 2)
        clients = seeded["clients"]
        path = seeded["path"]
        writer_tasks = seeded["writer_tasks"]
        probe_client_idx, probe_task = seeded["probe_task"]
        lead = clients[0]
        observer = clients[-1]

        snap_resp = _timed(collector, "snapshot_baseline", lead.get, path + "/snapshot")
        assert snap_resp is not None and snap_resp.status_code == 200
        snapshot_bytes = len(snap_resp.content)
        base_cursor = snap_resp.json()["cursor"]
        poll_resp = _timed(
            collector,
            "poll_empty_baseline",
            lead.get,
            path + "/events",
            params={"after": base_cursor},
        )
        assert poll_resp is not None and poll_resp.status_code == 200
        empty_poll_bytes = len(poll_resp.content)

        fake_provider = _make_fake_provider(delay_seconds=0.02)
        worker_settings = Settings(
            database_path=str(db_path),
            ai_disabled=False,
            hako_enabled=True,
            gigachat_free_quota_confirmed=True,
            hako_daily_requests=500,
            hako_queue_limit=200,
        )
        worker = Worker.for_local_provider(
            JobService(Database(str(db_path)), worker_settings), fake_provider
        )

        def worker_loop() -> None:
            nonlocal worker_runs
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                while not stop_event.is_set():
                    try:
                        if loop.run_until_complete(worker.once()):
                            worker_runs += 1
                            continue
                    except Exception as exc:
                        worker_errors.append(f"{type(exc).__name__}: {exc}")
                    time.sleep(0.05)
                for _ in range(25):
                    try:
                        if not loop.run_until_complete(worker.once()):
                            break
                        worker_runs += 1
                    except Exception as exc:
                        worker_errors.append(f"{type(exc).__name__}: {exc}")
                        break
            finally:
                loop.close()

        worker_thread = threading.Thread(target=worker_loop, daemon=True)
        worker_thread.start()

        def poller_fn(poller_idx: int) -> None:
            try:
                cli = clients[poller_idx % len(clients)]
                snap = _timed(collector, "snapshot", cli.get, path + "/snapshot")
                if snap is None or snap.status_code != 200:
                    return
                cursor = snap.json()["cursor"]
                while not stop_event.is_set():
                    r = _timed(
                        collector,
                        "poll_events",
                        cli.get,
                        path + "/events",
                        params={"after": cursor},
                    )
                    if r is not None and r.status_code == 200:
                        page = r.json()
                        if page.get("resync_required"):
                            refreshed = _timed(collector, "snapshot", cli.get, path + "/snapshot")
                            if refreshed is not None and refreshed.status_code == 200:
                                cursor = refreshed.json()["cursor"]
                        else:
                            if page.get("cursor"):
                                cursor = page["cursor"]
                            if page.get("events"):
                                _timed(
                                    collector, "snapshot_after_event", cli.get, path + "/snapshot"
                                )
                    stop_event.wait(poll_interval)
            except Exception as exc:
                execution_errors.append(f"poller_{poller_idx}:{type(exc).__name__}: {exc}")

        def writer_fn(writer_idx: int) -> None:
            try:
                client_idx, task_obj = writer_tasks[writer_idx]
                cli = clients[client_idx]
                task_url = f"{path}/plan/tasks/{task_obj['id']}"
                version = task_obj["version"]
                focus_ver = 0
                avatar_ver = 0
                for step in range(spec.ops_per_writer):
                    if stop_event.is_set():
                        break
                    f_resp = _timed(
                        collector,
                        "put_work_focus",
                        cli.put,
                        path + "/work-focus",
                        headers={"Idempotency-Key": f"wf-{writer_idx}-{step}"},
                        json={"expected_version": focus_ver, "task_id": task_obj["id"]},
                    )
                    if f_resp is not None and f_resp.status_code == 200:
                        focus_ver = f_resp.json()["version"]

                    b_resp = _timed(
                        collector,
                        "add_blocker",
                        cli.post,
                        task_url + "/blockers",
                        headers={"Idempotency-Key": f"blk-{writer_idx}-{step}"},
                        json={
                            "expected_version": version,
                            "kind": "technical",
                            "description": f"Load blocker {writer_idx}-{step}",
                        },
                    )
                    if b_resp is not None and b_resp.status_code == 200:
                        data = b_resp.json()
                        version = data["version"]
                        manual_ids = [
                            b["id"]
                            for b in data["execution"]["blockers"]
                            if b["source"] == "manual"
                        ]
                        if manual_ids:
                            r_resp = _timed(
                                collector,
                                "resolve_blocker",
                                cli.post,
                                f"{task_url}/blockers/{manual_ids[-1]}/resolve",
                                headers={"Idempotency-Key": f"res-{writer_idx}-{step}"},
                                json={"expected_version": version, "reason": "Cleared"},
                            )
                            if r_resp is not None and r_resp.status_code == 200:
                                version = r_resp.json()["version"]
                    elif b_resp is not None and b_resp.status_code == 409:
                        fresh = cli.get(task_url)
                        if fresh.status_code == 200:
                            version = fresh.json()["version"]

                    if step % 3 == 0:
                        av_resp = _timed(
                            collector,
                            "put_avatar",
                            cli.put,
                            "/api/v1/users/me/avatar",
                            json={"expected_version": avatar_ver, "data": {"body": f"shape{step}"}},
                        )
                        if av_resp is not None and av_resp.status_code == 200:
                            avatar_ver = av_resp.json()["version"]
                        inbox = _timed(
                            collector,
                            "get_notifications",
                            cli.get,
                            "/api/v1/notifications",
                            params={"unread_only": "true"},
                        )
                        if inbox is not None and inbox.status_code == 200:
                            rt = inbox.json().get("read_through")
                            if rt:
                                _timed(
                                    collector,
                                    "read_through",
                                    cli.post,
                                    "/api/v1/notifications/read-through",
                                    json={"read_through": rt},
                                )
            except Exception as exc:
                execution_errors.append(f"writer_{writer_idx}:{type(exc).__name__}: {exc}")

        def case_feeder() -> None:
            try:
                cur_case_ver = seeded["case_version"]
                for idx in range(spec.worker_jobs):
                    if stop_event.is_set():
                        break
                    r = _timed(
                        collector,
                        "post_candidate_case",
                        lead.post,
                        path + "/case/manual",
                        json={
                            "expected_version": cur_case_ver,
                            "text": f"{CASE_PREFIX} Candidate load iteration {idx}.",
                        },
                    )
                    if r is not None and r.status_code == 201:
                        case_obj = r.json()
                        cur_case_ver = case_obj["version"]
                        _timed(
                            collector,
                            "enqueue_case_analysis",
                            lead.post,
                            path + "/case/analysis",
                            headers={"Idempotency-Key": f"hako-load-{idx}"},
                            json={"case_version_id": case_obj["id"], "force": True},
                        )
                    time.sleep(0.1)
            except Exception as exc:
                execution_errors.append(f"case_feeder:{type(exc).__name__}: {exc}")

        def visibility_under_load_probe() -> None:
            nonlocal vis_load_missed
            try:
                probe_cli = clients[probe_client_idx]
                probe_url = f"{path}/plan/tasks/{probe_task['id']}"
                probe_ver = probe_task["version"]
                obs_snap = observer.get(path + "/snapshot")
                if obs_snap.status_code != 200:
                    execution_errors.append(f"vis_probe_init:http_{obs_snap.status_code}")
                    return
                obs_cur = obs_snap.json()["cursor"]
                for step in range(4):
                    if stop_event.is_set():
                        break
                    w = probe_cli.post(
                        probe_url + "/blockers",
                        headers={"Idempotency-Key": f"vis-load-blk-{step}"},
                        json={
                            "expected_version": probe_ver,
                            "kind": "technical",
                            "description": f"VisLoad {step}",
                        },
                    )
                    if w.status_code != 200:
                        vis_load_missed += 1
                        continue
                    body = w.json()
                    probe_ver = body["version"]
                    manual_ids = [
                        b["id"] for b in body["execution"]["blockers"] if b["source"] == "manual"
                    ]
                    blocker_id = manual_ids[-1]
                    ms, obs_cur = _wait_for_exact_blocker_delivery(
                        observer,
                        path,
                        obs_cur,
                        task_id=probe_task["id"],
                        expected_version=probe_ver,
                        blocker_id=blocker_id,
                        poll_interval=poll_interval,
                    )
                    if ms is None:
                        vis_load_missed += 1
                    else:
                        vis_load_samples.append(ms)
                    res_r = probe_cli.post(
                        f"{probe_url}/blockers/{blocker_id}/resolve",
                        headers={"Idempotency-Key": f"vis-load-res-{step}"},
                        json={"expected_version": probe_ver, "reason": "Done"},
                    )
                    if res_r.status_code == 200:
                        probe_ver = res_r.json()["version"]
            except Exception as exc:
                execution_errors.append(f"vis_load_probe:{type(exc).__name__}: {exc}")

        load_start = time.perf_counter()
        pool = ThreadPoolExecutor(max_workers=len(writer_tasks) + spec.pollers + 2)
        try:
            poller_futs = [pool.submit(poller_fn, i) for i in range(spec.pollers)]
            writer_futs = [pool.submit(writer_fn, i) for i in range(len(writer_tasks))]
            feeder_fut = pool.submit(case_feeder)
            vis_fut = pool.submit(visibility_under_load_probe)

            for label, fut in [
                *[(f"writer_{i}", f) for i, f in enumerate(writer_futs)],
                ("case_feeder", feeder_fut),
                ("vis_load_probe", vis_fut),
            ]:
                try:
                    fut.result(timeout=120.0)
                except FuturesTimeoutError:
                    execution_errors.append(f"{label}:timeout")
                except Exception as exc:
                    execution_errors.append(f"{label}:{type(exc).__name__}: {exc}")
        finally:
            stop_event.set()
            for i, fut in enumerate(locals().get("poller_futs", [])):
                try:
                    fut.result(timeout=15.0)
                except FuturesTimeoutError:
                    execution_errors.append(f"poller_{i}:shutdown_timeout")
                except Exception as exc:
                    execution_errors.append(f"poller_{i}:{type(exc).__name__}: {exc}")
            pool.shutdown(wait=False, cancel_futures=True)

        worker_thread.join(timeout=15.0)
        if worker_thread.is_alive():
            execution_errors.append("fake_worker:shutdown_timeout")
        load_seconds = round(time.perf_counter() - load_start, 2)

        # At-rest exact delivery probe (5 samples with configured poll_interval)
        obs_snap = observer.get(path + "/snapshot")
        obs_snap.raise_for_status()
        obs_cur = obs_snap.json()["cursor"]
        probe_cli = clients[probe_client_idx]
        probe_url = f"{path}/plan/tasks/{probe_task['id']}"
        probe_ver = probe_cli.get(probe_url).json()["version"]
        for step in range(5):
            w = probe_cli.post(
                probe_url + "/blockers",
                headers={"Idempotency-Key": f"vis-rest-blk-{step}"},
                json={
                    "expected_version": probe_ver,
                    "kind": "technical",
                    "description": f"VisRest {step}",
                },
            )
            if w.status_code != 200:
                vis_rest_missed += 1
                continue
            body = w.json()
            probe_ver = body["version"]
            blocker_id = [
                b["id"] for b in body["execution"]["blockers"] if b["source"] == "manual"
            ][-1]
            ms, obs_cur = _wait_for_exact_blocker_delivery(
                observer,
                path,
                obs_cur,
                task_id=probe_task["id"],
                expected_version=probe_ver,
                blocker_id=blocker_id,
                poll_interval=poll_interval,
            )
            if ms is None:
                vis_rest_missed += 1
            else:
                vis_rest_samples.append(ms)
            res_r = probe_cli.post(
                f"{probe_url}/blockers/{blocker_id}/resolve",
                headers={"Idempotency-Key": f"vis-rest-res-{step}"},
                json={"expected_version": probe_ver, "reason": "Done"},
            )
            if res_r.status_code == 200:
                probe_ver = res_r.json()["version"]

        integrity = _check_integrity(db_path)
        result: dict[str, Any] = {
            "scenario": spec.name,
            "team_size": spec.team_size,
            "task_count": spec.task_count,
            "writers": len(writer_tasks),
            "pollers": spec.pollers,
            "mode": mode,
            "poll_interval_s": poll_interval,
            "requested_journal_mode": requested_journal,
            "configured_journal_mode": configured_journal,
            "seed_seconds": seed_seconds,
            "load_seconds": load_seconds,
            "setup_notes": seeded["setup_notes"],
            "snapshot_bytes": snapshot_bytes,
            "empty_poll_bytes": empty_poll_bytes,
            "expected_worker_jobs": spec.worker_jobs,
            "fake_worker_calls": fake_provider.calls,
            "fake_worker_completed_loops": worker_runs,
            "fake_worker_errors": worker_errors,
            "execution_errors": execution_errors,
            "visibility_under_load": _summarize_visibility(vis_load_samples, vis_load_missed),
            "visibility_at_rest": _summarize_visibility(vis_rest_samples, vis_rest_missed),
            "metrics": collector.summary(duration_seconds=load_seconds),
            "integrity": integrity,
        }
        result["verdict"] = evaluate_scenario_verdict(result)
        return result
    finally:
        stop_event.set()
        if worker_thread is not None and worker_thread.is_alive():
            worker_thread.join(timeout=5.0)
        for cli in seeded.get("clients", []):
            try:
                cli.__exit__(None, None, None)
            except Exception:
                pass
        if process is not None:
            _stop_uvicorn(process)


def _format_markdown(report: dict[str, Any]) -> str:
    env = report["environment"]
    lines = [
        "# hakai. — Отчёт нагрузочного тестирования backend",
        "",
        f"- **Дата (UTC):** {report['generated_at']}",
        (
            f"- **Окружение:** `{env['platform']}` · "
            f"Python `{env['python']}` · CPU `{env['cpu_count']}`"
        ),
        (
            f"- **Режим:** `{report['mode']}` · "
            f"**Journal mode:** `{report['requested_journal_mode']}` · "
            f"**Polling interval:** `{report['poll_interval_s']}s`"
        ),
        "",
        (
            "| Сценарий | Команда | Задачи | Throughput (ops/s) | Error rate "
            "| Poll p50/p95/p99 (ms) | Blocker p50/p95/p99 (ms) | 503 SQLite | Storage (B) "
            "| Worker calls | Verdict |"
        ),
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for item in report["scenarios"]:
        m = item["metrics"]
        ops = m["operations"]
        poll = ops.get("poll_events", {})
        blk = ops.get("add_blocker", {})
        poll_s = f"{poll.get('p50_ms', '-')}/{poll.get('p95_ms', '-')}/{poll.get('p99_ms', '-')}"
        blk_s = f"{blk.get('p50_ms', '-')}/{blk.get('p95_ms', '-')}/{blk.get('p99_ms', '-')}"
        verdict = "PASS" if item["verdict"]["ok"] else "FAIL"
        lines.append(
            f"| `{item['scenario']}` | {item['team_size']} | {item['task_count']} "
            f"| {m.get('throughput_ops_s', '-')} | {m.get('error_rate', '-')} "
            f"| {poll_s} | {blk_s} | {m.get('sqlite_busy_503', 0)} "
            f"| {item['integrity'].get('total_storage_bytes', 0)} "
            f"| {item['fake_worker_calls']} | {verdict} |"
        )
    lines.extend(
        [
            "",
            "## Ограничения методологии",
            "",
            (
                "- Все прогоны выполняются локально (loopback `127.0.0.1` или in-process "
                "`TestClient`) без сетевой задержки интернета и без браузерного рендеринга."
            ),
            (
                "- Реальные вызовы GigaChat и чтение `.env`/API-ключей принудительно "
                "заблокированы; фоновый `Worker` использует синтетический `FakeCaseProvider`."
            ),
            (
                "- При сидинге команд >15 участников с одного loopback IP очищается "
                "`auth_attempts` (фиксируется в `setup_notes`); фаза нагрузки идёт без обходов."
            ),
            (
                "- Вердикт `PASS` требует целостности SQLite, совпадения `journal_mode`, "
                "отсутствия `5xx`/транспортных/неожиданных `4xx` ошибок, реальной работы "
                "воркера и доставки всех тестовых изменений в пределах 5 секунд."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run reproducible offline backend load tests.")
    parser.add_argument("--out", type=Path, default=None, help="Base output directory.")
    parser.add_argument(
        "--mode",
        choices=("uvicorn", "testclient"),
        default="uvicorn",
        help="Run against real loopback Uvicorn (default) or in-process TestClient.",
    )
    parser.add_argument(
        "--include-50",
        action="store_true",
        help="Include the 50-participant / 100-task boundary scenario.",
    )
    parser.add_argument(
        "--wal",
        action="store_true",
        help="Enable SQLite WAL mode on the test database before load.",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="Polling interval in seconds (default: 2.0, comparable to BE-008 Final).",
    )
    args = parser.parse_args()

    run_dir = prepare_isolated_run_dir(args.out)
    scenarios = list(DEFAULT_SCENARIOS) + ([LARGE_SCENARIO] if args.include_50 else [])
    results = [
        _run_scenario(spec, args.mode, args.wal, args.poll_interval, run_dir) for spec in scenarios
    ]

    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": args.mode,
        "requested_journal_mode": "wal" if args.wal else "delete",
        "poll_interval_s": args.poll_interval,
        "run_dir": str(run_dir),
        "environment": {
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
        },
        "scenarios": results,
    }
    json_path = run_dir / "load_report.json"
    md_path = run_dir / "load_report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(_format_markdown(report), encoding="utf-8")
    print(f"Saved load report to {json_path} and {md_path}")

    return 0 if all(item["verdict"]["ok"] for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
