"""Local-only integrated check. Needs Playwright + installed Chromium, npm ci and backend deps.
Run with system python containing playwright. Writes only the chosen output directory.
"""

import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    output = Path(os.environ.get("HAKAI_TEST_OUTPUT", ROOT / "run/browser")).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        env = dict(
            os.environ,
            DATABASE_PATH=str(Path(d) / "accept.db"),
            AUTH_SECURE_COOKIE="false",
            AI_DISABLED="true",
            HAKO_ENABLED="false",
            PYTHONPATH=str(ROOT),
        )
        py = os.environ.get(
            "HAKAI_PYTHON",
            str(ROOT / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")),
        )
        processes = []
        checks = []
        errors = []

        def run(args, cwd, log):
            o = open(output / log, "w")
            p = subprocess.Popen(args, cwd=cwd, env=env, stdout=o, stderr=subprocess.STDOUT)
            processes.append((p, o))
            return p

        def wait(port):
            for _i in range(120):
                try:
                    with socket.create_connection(("127.0.0.1", port), 0.5):
                        return
                except OSError:
                    time.sleep(0.25)
            raise RuntimeError("Port not ready: " + str(port))

        def record(s):
            checks.append(s)
            print("PASS", s, flush=True)

        def save():
            (output / "assertions.json").write_text(
                json.dumps({"checks": checks, "pageerrors": errors}, ensure_ascii=False, indent=2)
            )

        try:
            run(
                [py, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
                ROOT,
                "backend.log",
            )
            wait(8000)
            users = json.loads(
                subprocess.check_output([py, str(ROOT / "scripts/seed_r06.py")], cwd=ROOT, env=env)
            )
            vite = ROOT / "frontend/node_modules/vite/bin/vite.js"
            subprocess.run(
                ["node", str(vite), "build", "--outDir", str(Path(d) / "dist")],
                cwd=ROOT / "frontend",
                check=True,
                env=env,
            )
            run(
                [
                    "node",
                    str(vite),
                    "preview",
                    "--outDir",
                    str(Path(d) / "dist"),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "5173",
                ],
                ROOT / "frontend",
                "vite.log",
            )
            wait(5173)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    executable_path=os.environ.get("HAKAI_CHROMIUM") or None,
                    headless=True,
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--enable-unsafe-swiftshader",
                        "--use-gl=angle",
                        "--use-angle=swiftshader",
                    ],
                )
                pg = browser.new_page(
                    viewport={"width": 1360, "height": 850}, reduced_motion="reduce"
                )
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.set_default_timeout(30000)

                def login(page, role):
                    page.goto("http://127.0.0.1:5173", wait_until="domcontentloaded")
                    page.get_by_label("Логин", exact=True).fill(users[role]["username"])
                    page.get_by_label("Пароль", exact=True).fill(users[role]["password"])
                    page.get_by_role("button", name="Войти", exact=True).click()
                    page.get_by_role("button", name="Архипелаг идей", exact=False).click()
                    page.get_by_role("heading", name="Тихая гавань").wait_for()

                def task(page):
                    page.get_by_role("navigation", name="Основная навигация").get_by_role(
                        "button", name="Задачи"
                    ).click()
                    page.get_by_role("button", name="Собрать прототип маяка", exact=False).click()
                    page.get_by_role("heading", name="Собрать прототип маяка").wait_for()

                def act(page, label, values=None, checks=None):
                    if checks is None:
                        checks = []
                    if values is None:
                        values = {}
                    page.get_by_role("button", name=label, exact=True).click()
                    form = page.locator("form.action-form")
                    for k, v in values.items():
                        form.locator('[name="' + k + '"]').fill(v)
                    for name in checks:
                        form.locator('[name="' + name + '"]').first.check()
                    form.get_by_role("button", name="Подтвердить действие").click()
                    page.get_by_text("Сохранено на сервере.", exact=True).wait_for()

                login(pg, "lead")
                record("cookie login, project hub, rendered world")
                pg.screenshot(path=str(output / "world.png"))
                pg.get_by_role("button", name="Увеличить").click()
                assert pg.locator(".camera-tools").inner_text().find("122%") >= 0
                pg.get_by_role("button", name="Общий вид").click()
                record("world zoom and fit")
                pg.get_by_role("button", name="Мир проекта", exact=False).click()
                pg.get_by_role("button", name="Сад сигналов", exact=True).click()
                pg.get_by_role("heading", name="Сад сигналов").wait_for()
                record("alternate geometry world")
                task(pg)
                act(pg, "Начать задачу")
                record("persisted task start")
                act(pg, "Сообщить о блокере", {"description": "Нет подтверждения сборки"})
                act(pg, "Снять блокер", {"reason": "Журнал сборки проверен"})
                record("blocker and resolution")
                act(pg, "Сохранить отчёт", {"summary": "Прототип собран; маршрут проверен вручную"})
                act(
                    pg,
                    "Добавить доказательство",
                    {"proof": "Открыл страницу. Кнопка показала результат."},
                )
                act(pg, "Отправить на проверку", {"reason": "Материалы готовы"})
                record("saved report, evidence, submission")
                rv = browser.new_page(
                    viewport={"width": 1100, "height": 800}, reduced_motion="reduce"
                )
                rv.set_default_timeout(30000)
                rv.on("pageerror", lambda e: errors.append(str(e)))
                login(rv, "review")
                task(rv)
                act(
                    rv,
                    "Проверить критерий",
                    {"method": "Повторил сценарий", "reason": "Проверка воспроизведена"},
                    ["proofid"],
                )
                act(
                    rv,
                    "Принять результат",
                    {
                        "reason": "Результат принят",
                        "manual": "Независимый участник проверил прототип",
                        "limit": "Локальный прототип без проверки производительности",
                    },
                )
                record("independent result acceptance and critical manual check")
                pg.reload(wait_until="domcontentloaded")
                pg.get_by_role("heading", name="Сад сигналов").wait_for()
                assert "1 подтверждено из 2" in pg.locator(".statusbar").inner_text()
                record("progress and map survive browser reload")
                pg.get_by_role("button", name="Открыть Hako").click()
                pg.get_by_label("Новая запись").fill("Веха проверена")
                pg.get_by_role("button", name="Сохранить сообщение").click()
                pg.get_by_text("Веха проверена", exact=True).wait_for()
                assert "Ответы ИИ недоступны" in pg.locator(".journal-intro").inner_text()
                record("persisted human chat, truthful AI unavailable")
                for vp in [(390, 844), (360, 700), (768, 530)]:
                    pg.set_viewport_size({"width": vp[0], "height": vp[1]})
                    pg.get_by_role("navigation").get_by_role("button", name="Маршрут").click()
                    pg.get_by_role("heading", name="Маршрут проекта").wait_for()
                    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                    pg.screenshot(path=str(output / ("route-" + str(vp[0]) + ".png")))
                    record("responsive route " + str(vp))
                assert not errors, errors
                browser.close()
        finally:
            save()
            for proc, log in reversed(processes):
                proc.terminate()
                proc.wait()
                log.close()


if __name__ == "__main__":
    main()
