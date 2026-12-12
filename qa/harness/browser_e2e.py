"""WP6: браузерная попытка на реальном frontend + backend.

Поднимает uvicorn (:8000) и Vite (:5173), открывает UI в Chromium и фиксирует
фактическое поведение: отсутствие экрана входа, 401 при загрузке, 403 при
записи из UI из-за отсутствия X-Hakai-CSRF. Это НЕ product E2E: полный
сценарий недоступен, поэтому итог — BLOCKED с подтверждённой причиной.

Запуск:
    .venv/bin/python qa/harness/browser_e2e.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "qa/evidence/browser"
OUT = OUT_DIR / "E2E_RESULT.json"
API = "/api/v1"
BACKEND = "http://127.0.0.1:8000"
FRONTEND = "http://127.0.0.1:5173"
PASSPHRASE = "qa browser password 2026"


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def wait_free(port: int, timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if port_free(port):
            return True
        time.sleep(0.25)
    return False


def wait_for(url: str, process: subprocess.Popen, log: Path, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"process exited early: {log.read_text(encoding='utf-8')[-3000:]}")
        try:
            with httpx.Client(timeout=2) as probe:
                if probe.get(url).status_code < 500:
                    return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"timeout waiting for {url}")


def start(
    command: list[str], cwd: Path, log_path: Path, env: dict[str, str]
) -> tuple[subprocess.Popen, Any]:
    log = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return process, log


def stop(process: subprocess.Popen, log: Any) -> None:
    try:
        os.killpg(os.getpgid(process.pid), 15)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(process.pid), 9)
        except ProcessLookupError:
            pass
    log.close()


def api_calls(responses: list[dict[str, Any]], method: str, suffix: str) -> list[dict[str, Any]]:
    return [item for item in responses if item["method"] == method and item["url"].endswith(suffix)]


def main() -> int:
    for port in (8000, 5173):
        if not wait_free(port):
            print(f"FAIL  port {port} is busy; stop the process and retry")
            return 1
    if shutil.which("npm") is None:
        print("FAIL  npm is not available")
        return 1

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    checks: list[dict[str, Any]] = []
    failure: str | None = None
    responses: list[dict[str, Any]] = []
    console: list[dict[str, str]] = []

    with tempfile.TemporaryDirectory(prefix="hako-browser-") as tmp:
        tmp_path = Path(tmp)
        backend_log = tmp_path / "backend.log"
        frontend_log = tmp_path / "frontend.log"
        env = os.environ | {
            "DATABASE_PATH": str(tmp_path / "browser.sqlite3"),
            "AUTH_SECURE_COOKIE": "false",
            "AI_DISABLED": "true",
            "HAKO_ENABLED": "false",
        }
        backend, backend_handle = start(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
            ],
            ROOT,
            backend_log,
            env,
        )
        frontend: subprocess.Popen | None = None
        frontend_handle: Any = None
        try:
            wait_for(BACKEND + API + "/health", backend, backend_log)
            frontend, frontend_handle = start(
                [
                    "npm",
                    "run",
                    "dev",
                    "--",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "5173",
                    "--strictPort",
                ],
                ROOT / "frontend",
                frontend_log,
                os.environ,
            )
            wait_for(FRONTEND, frontend, frontend_log)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                context = browser.new_context(viewport={"width": 1440, "height": 960})
                page = context.new_page()
                page.on(
                    "response",
                    lambda response: responses.append(
                        {
                            "method": response.request.method,
                            "url": response.url,
                            "status": response.status,
                        }
                    )
                    if "/api/v1" in response.url
                    else None,
                )
                page.on(
                    "console",
                    lambda message: console.append(
                        {"type": message.type, "text": message.text[:300]}
                    )
                    if message.type in {"error", "warning"}
                    else None,
                )

                page.goto(FRONTEND, wait_until="domcontentloaded")
                page.screenshot(path=str(OUT_DIR / "01_landing.png"), full_page=True)
                checks.append(
                    {
                        "name": "landing_renders",
                        "status": "PASS" if page.title() else "FAIL",
                        "detail": page.title(),
                    }
                )

                page.goto(FRONTEND + "/#/projects", wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                unauth_text = page.locator("body").inner_text()
                page.screenshot(path=str(OUT_DIR / "02_projects_unauth.png"), full_page=True)
                unauth_401 = any(
                    item["url"].endswith("/projects?limit=100&offset=0") and item["status"] == 401
                    for item in responses
                )
                has_login_ui = (
                    page.locator("input[type=password]").count()
                    + page.get_by_role(
                        "button", name=re.compile("войти|вход", re.IGNORECASE)
                    ).count()
                )
                checks.append(
                    {
                        "name": "unauthenticated_state",
                        "status": "PASS" if unauth_401 and has_login_ui == 0 else "FAIL",
                        "detail": {
                            "http_401": unauth_401,
                            "login_controls": has_login_ui,
                            "body_excerpt": unauth_text[:220],
                        },
                    }
                )

                registered = page.evaluate(
                    """async (payload) => {
                        const response = await fetch('/api/v1/auth/register', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json', 'X-Hakai-CSRF': '1'},
                            body: JSON.stringify(payload)
                        });
                        return {status: response.status, body: await response.text()};
                    }""",
                    {
                        "username": "browser_qa",
                        "password": PASSPHRASE,
                        "display_name": "Browser QA",
                    },
                )
                if registered["status"] != 201:
                    raise RuntimeError(
                        f"register in page: {registered['status']} {registered['body']}"
                    )

                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(1500)
                auth_text = page.locator("body").inner_text()
                page.screenshot(path=str(OUT_DIR / "03_projects_authenticated.png"), full_page=True)
                auth_200 = any(
                    item["url"].endswith("/projects?limit=100&offset=0") and item["status"] == 200
                    for item in responses
                )
                cookies = [cookie["name"] for cookie in context.cookies()]
                checks.append(
                    {
                        "name": "session_cookie_shared_with_ui",
                        "status": "PASS" if auth_200 and "Войдите" not in auth_text else "FAIL",
                        "detail": {
                            "register": registered["status"],
                            "projects_200": auth_200,
                            "cookies": cookies,
                            "body_excerpt": auth_text[:220],
                        },
                    }
                )

                page.goto(FRONTEND + "/#/projects/new", wait_until="domcontentloaded")
                page.wait_for_timeout(800)
                debug_text = page.locator("body").inner_text()
                name_input = page.get_by_label("Название проекта")
                if name_input.count() == 0:
                    name_input = page.locator("form input").first
                name_input.fill("Browser QA project")
                before = len([item for item in responses if item["url"].endswith("/projects")])
                page.get_by_role("button", name="Начать с наставником").click()
                page.wait_for_timeout(1200)
                page.screenshot(path=str(OUT_DIR / "04_create_csrf_error.png"), full_page=True)
                creates = [
                    item
                    for item in api_calls(responses, "POST", "/api/v1/projects")
                    if item["status"] >= 400
                ]
                alert_text = (
                    page.locator("[role=alert]").first.inner_text()
                    if page.locator("[role=alert]").count()
                    else ""
                )
                checks.append(
                    {
                        "name": "ui_create_without_csrf",
                        "status": "PASS" if creates and creates[-1]["status"] == 403 else "FAIL",
                        "detail": {
                            "pre_create_body": debug_text[:300],
                            "requests": len(responses),
                            "new_responses": len(responses) - before,
                            "post_status": creates[-1]["status"] if creates else None,
                            "alert": alert_text[:200],
                        },
                    }
                )

                direct = page.evaluate(
                    """async () => {
                        const response = await fetch('/api/v1/projects', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json', 'X-Hakai-CSRF': '1'},
                            body: JSON.stringify({name: 'CSRF control project'})
                        });
                        return {status: response.status, body: await response.text()};
                    }"""
                )
                checks.append(
                    {
                        "name": "same_write_with_csrf",
                        "status": "PASS" if direct["status"] == 201 else "FAIL",
                        "detail": {"status": direct["status"]},
                    }
                )

                reduced = browser.new_context(
                    viewport={"width": 1440, "height": 960}, reduced_motion="reduce"
                )
                reduced_page = reduced.new_page()
                reduced_page.goto(FRONTEND, wait_until="domcontentloaded")
                reduced_page.wait_for_timeout(500)
                motion = reduced_page.evaluate(
                    """() => {
                        let button = document.querySelector('button');
                        const injected = !button;
                        if (!button) {
                            button = document.createElement('button');
                            document.body.appendChild(button);
                        }
                        const form = document.querySelector('.liquid-form');
                        const buttonStyle = getComputedStyle(button);
                        const formStyle = form ? getComputedStyle(form) : null;
                        return {
                            injectedButton: injected,
                            buttonTransition: buttonStyle.transitionDuration,
                            formAnimation: formStyle ? formStyle.animationName : 'none'
                        };
                    }"""
                )
                reduced.close()
                checks.append(
                    {
                        "name": "reduced_motion_static",
                        "status": "PASS"
                        if motion["buttonTransition"] in {"0s", "0s, 0s"}
                        and motion["formAnimation"] in {"none", ""}
                        else "FAIL",
                        "detail": motion,
                    }
                )

                mobile = browser.new_context(
                    viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
                )
                mobile_page = mobile.new_page()
                mobile_page.goto(FRONTEND, wait_until="domcontentloaded")
                mobile_page.wait_for_timeout(700)
                layout = mobile_page.evaluate(
                    """() => ({
                        innerWidth: window.innerWidth,
                        scrollWidth: document.documentElement.scrollWidth,
                        title: document.title,
                        navButton: Boolean(
                            document.querySelector('[aria-label="Открыть навигацию"]')
                        )
                    })"""
                )
                mobile_page.screenshot(path=str(OUT_DIR / "05_mobile_landing.png"), full_page=True)
                mobile.close()
                checks.append(
                    {
                        "name": "mobile_landing_no_overflow",
                        "status": "PASS"
                        if layout["scrollWidth"] <= layout["innerWidth"] + 1
                        and bool(layout["title"])
                        else "FAIL",
                        "detail": layout,
                    }
                )

                browser.close()
        except Exception as exc:  # noqa: BLE001 - evidence must record the failure
            failure = f"{type(exc).__name__}: {exc}"
        finally:
            if frontend is not None:
                stop(frontend, frontend_handle)
            stop(backend, backend_handle)

        backend_tail = backend_log.read_text(encoding="utf-8")[-2000:]
        frontend_tail = frontend_log.read_text(encoding="utf-8")[-2000:]

    blocker_confirmed = (
        failure is None and len(checks) == 7 and all(check["status"] == "PASS" for check in checks)
    )
    result = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "product_base": next(
            line.split(":", 1)[1].strip()
            for line in (ROOT / "qa/BASE_AND_HEAD.txt").read_text(encoding="utf-8").splitlines()
            if line.startswith(("PRODUCT_BASE:", "BASE_SHA:", "HEAD:"))
        ),
        "harness_commit": subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip(),
        "status": "BLOCKED" if blocker_confirmed else "FAIL",
        "blocker": (
            "Frontend has no login screen and does not send X-Hakai-CSRF; "
            "UI writes are rejected with 403 while the same write with the header succeeds."
        )
        if blocker_confirmed
        else None,
        "checks": checks,
        "failure": failure,
        "console": console,
        "api_calls": responses,
        "screenshots": sorted(path.name for path in OUT_DIR.glob("*.png")),
        "not_run": [
            "full browser product flow with roles, lobby, plan and task execution",
            "full multi-page mobile and tablet visual review",
            "real AI answers in the browser",
        ],
        "backend_log_tail": backend_tail,
        "frontend_log_tail": frontend_tail,
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for check in checks:
        print(f"{check['status']}  {check['name']}")
    if failure:
        print(f"FAIL  {failure}")
    print(f"status={result['status']}, evidence={OUT.relative_to(ROOT)}")
    return 0 if blocker_confirmed else 1


if __name__ == "__main__":
    raise SystemExit(main())
