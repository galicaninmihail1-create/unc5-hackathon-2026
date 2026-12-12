# RUNBOOK — минимальный smoke на итоговой сборке

Дата: 12.12.2026. База: `0f2a2d7` (BE-009.2D). Проверено на macOS arm64,
Python 3.12.0, Node 26.15.0, npm 11.21.3.

Цель: за 10–15 минут воспроизвести то, что подтверждено в этой поставке,
и честно отделить PASS от NOT RUN. Команды выполняются из корня репозитория.
Перед прогоном подставьте фактический SHA итоговой сборки вместо `<SHA>`.

## 1. Подготовка окружения

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r backend/requirements-dev.txt
.venv/bin/pip install -r qa/requirements-qa.txt
.venv/bin/pip check
```

`qa/requirements-qa.txt` — только QA-зависимости (Playwright). В
`backend/requirements.txt` они не добавляются.

Frontend:

```bash
cd frontend
npm ci
npm run typecheck
npm run build
cd ..
```

Ожидание: `typecheck` без ошибок, `vite build` завершается успешно.
Лог-образец: `qa/TEST_RESULTS/02_frontend_build.log`.

## 2. Offline-регрессия продукта

```bash
.venv/bin/python -m pytest -q
```

Ожидание на базе `0f2a2d7`: `444 passed, 1 warning`, exit 0.
После merge число может измениться — фиксируйте фактическое, не копируйте
историческое. QA-каталог `qa/` в `testpaths` не входит.

## 3. Контрактные fixtures (не приёмка продукта)

```bash
.venv/bin/python -m pytest qa/harness -q
```

Ожидание на базе: `243 passed`, exit 0. Это проверка формы `operations.json`,
fixtures и отсутствия квот/секретов, а не работа продукта.

## 4. Живой HTTP smoke (основной срез)

```bash
.venv/bin/python qa/harness/smoke_live.py
```

Скрипт сам поднимает `uvicorn` на свободном порту с временной SQLite,
работает двумя независимыми сессиями и удаляет БД после прогона.
Ожидание на базе: exit 0, **20 проверок PASS**.
Evidence: `qa/evidence/SMOKE_LIVE.json`; лог: `qa/TEST_RESULTS/04_smoke_live.log`.

Что проверяется: health, 401 без сессии, 403 без CSRF, создание проекта,
отсутствие выдуманного дедлайна, две сессии и ACL, лобби, выбор концепции,
роли, отказ циклического плана, утверждение плана, блокировка зависимой
задачи, отчёт не завершает задачу, `ai_unavailable`, ручная критическая
проверка, snapshot/work-state, events cursor, threads/privacy, memory ACL,
logout.

Что **не** проверяется: реальный GigaChat, качество ответов, браузерный
E2E, границы команд 2/6/20/50/51, конкурентные операции, backup/restore.

Если нужен ручной backend:

```bash
DATABASE_PATH="$PWD/qa/artifacts/smoke.sqlite3" \
AUTH_SECURE_COOKIE=false AI_DISABLED=true HAKO_ENABLED=false \
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

`AUTH_SECURE_COOKIE=false` нужен только для локального HTTP: иначе cookie
`__Host-hakai_session` выставляется с `Secure` и не отправляется по http.
На реальном HTTPS оставляйте значение по умолчанию (`true`).

## 5. Браузерный слой

```bash
.venv/bin/python -m playwright install chromium
.venv/bin/python qa/harness/browser_e2e.py
```

Скрипт требует свободные порты **8000** и **5173**; сам поднимает uvicorn и
Vite, снимает скриншоты и сетевые ответы. Ожидание на базе: exit 0,
5 наблюдений PASS, итоговый статус **BLOCKED** — это подтверждение блокера,
а не успешный продуктовый E2E.

Причина: у frontend нет экрана входа и заголовка `X-Hakai-CSRF`; создание
проекта из UI даёт 403, тот же запрос с заголовком — 201.
Evidence: `qa/evidence/browser/E2E_RESULT.json` и `*.png`;
лог: `qa/TEST_RESULTS/05_browser_e2e.log`.
Подробности: `qa/BROWSER_E2E_STATUS.md`.

Если порт занят:

```bash
lsof -ti tcp:8000 -sTCP:LISTEN
lsof -ti tcp:5173 -sTCP:LISTEN
# завершите именно найденные PID, не убивайте чужие процессы
```

## 6. Чистый прогон с нуля

```bash
rm -rf qa/artifacts/*
rm -f qa/evidence/SMOKE_LIVE.json qa/evidence/browser/*.png qa/evidence/browser/E2E_RESULT.json
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest qa/harness -q
.venv/bin/python qa/harness/smoke_live.py
.venv/bin/python qa/harness/browser_e2e.py
```

`qa/artifacts/` и временные SQLite в git не попадают. Реальные `.env`,
токены и персональные данные в командах не используются.

## 7. Критерии допуска итоговой сборки

Сборка считается готовой к демонстрации только если одновременно:

- `pytest -q` — exit 0;
- `pytest qa/harness -q` — exit 0;
- `smoke_live.py` — exit 0, все 20 проверок PASS;
- `browser_e2e.py` — 5 наблюдений PASS и подтверждённый BLOCKED **или**
  полноценный E2E после устранения D-002;
- `git diff --check` — без ошибок;
- в логах и evidence нет секретов, `.env`, реальных БД и персональных данных;
- реальные вызовы GigaChat не выполнялись без отдельного допуска
  (AUD-001 / F-05 / R-06).

## 8. Что считать доказательством

- PASS — только реальный HTTP/браузер/скрипт с сохранённым логом.
- FIXTURE/MOCK — не PASS продукта.
- Пустой `actual`/`evidence` — не PASS.
- Исторический PASS не переносится на новую сборку.
- Если проверка не запускалась — `NOT RUN`, если зависит от чужого модуля —
  `BLOCKED`, если выполнена частично — `PARTIAL`.

## 9. Типовые сбои

| Симптом | Причина | Действие |
|---|---|---|
| 401 на `/api/v1/projects` в UI | нет сессии | это ожидаемо без экрана входа; см. D-002 |
| 403 `csrf_rejected` при создании из UI | frontend не шлёт `X-Hakai-CSRF` | подтверждённый дефект D-002, не ошибка запуска |
| `address already in use` | занят 8000/5173 | освободить порт, повторить |
| cookie не отправляется по http | `AUTH_SECURE_COOKIE=true` | для локального HTTP выставить `false` |
| `ai_unavailable` | AI отключён или недоступен | это корректный безопасный отказ, ручной режим должен работать |
| браузер не установлен | нет Chromium | `.venv/bin/python -m playwright install chromium` |
