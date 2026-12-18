# RUNBOOK — воспроизведение проверок на актуальной сборке

Дата: 18.12.2026. База: `main` @ `c24f844` (ветка
`develop_local`, основной каталог репозитория). Проверено на macOS arm64, Python 3.12.0,
Node 26.15.0, npm 11.21.3.

Цель: воспроизвести доказательства на актуальной сборке и честно отделить
PASS от PARTIAL/BLOCKED/NOT RUN. Команды выполняются из корня репозитория.
Перед прогоном на другом SHA подставьте его фактическое значение.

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

Ожидание на `c24f844`: `npm ci` — 83 packages, 0 vulnerabilities;
`tsc --noEmit` без ошибок; `vite build` — 1586 modules, ~1.44s.
Лог-образец: `qa/TEST_RESULTS/02_frontend_build.log`.

## 2. Offline-регрессия продукта

```bash
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python -m pytest -q \
  > qa/TEST_RESULTS/01_pytest_baseline.log 2>&1
```

Ожидание на `c24f844`: exit 0, **945 passed, 1 warning**, ~723s (12 мин).
Единственное предупреждение — Starlette `TestClient` deprecation
(`anyio.abc.BlockingPortal`), не дефект продукта. QA-каталог `qa/` в
`testpaths` не входит. После изменений число может отличаться — фиксируйте
фактическое, не копируйте историческое.

## 3. Целевой backend-retest доставленных функций

```bash
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python -m pytest -q \
  tests/test_guest_lifecycle.py tests/test_governance.py \
  tests/test_collective_access.py tests/test_collective_work.py \
  tests/test_mentor_boundaries.py tests/test_mentor_reviews.py \
  tests/test_mentor_scope.py tests/test_mentor_and_defense.py \
  tests/test_group_lineage.py tests/test_moderation_scope.py \
  tests/test_problem_conflict.py tests/test_discussions.py \
  tests/test_discussion_dialogue.py tests/test_hako_discussions_http.py \
  tests/test_hako_mini.py tests/test_hako_package_delivery.py \
  tests/test_package_handoffs.py tests/test_hako_work_package.py \
  tests/test_work_support.py tests/test_personal_data.py \
  tests/test_external_processing.py tests/test_external_handoff.py \
  tests/test_external_projection.py tests/test_external_revocation.py \
  tests/test_external_safety.py tests/test_privacy_restore.py \
  tests/test_data_lifecycle.py tests/test_history_deletion.py \
  tests/test_retention.py tests/test_ops_dr018.py \
  tests/test_account_lifecycle.py \
  2>&1 | tee qa/TEST_RESULTS/06_backend_delivery_retest.log
```

Ожидание на `c24f844`: **321 passed, 1 warning**, ~313s. Это HTTP-тесты
через FastAPI `TestClient` на временной SQLite (in-process), они
подтверждают маршруты и логику backend, но не живой сетевой слой и не UI.

## 4. Контрактные fixtures (не приёмка продукта)

```bash
.venv/bin/python -m pytest qa/harness -q
```

Ожидание на `c24f844`: **243 passed in 0.10s**, exit 0. Это проверка формы
контрактных fixtures, отсутствия квот/секретов, а не работа продукта.

## 5. Живой HTTP smoke (основной срез)

```bash
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python qa/harness/smoke_live.py \
  2>&1 | tee qa/TEST_RESULTS/04_smoke_live.log
```

Скрипт сам поднимает `uvicorn` на свободном порту с временной SQLite,
работает двумя независимыми сессиями и удаляет БД после прогона.
Ожидание на `c24f844`: exit 0, **23 проверки PASS**.
Evidence: `qa/evidence/SMOKE_LIVE.json` (`product_base` = `c24f844...`);
лог: `qa/TEST_RESULTS/04_smoke_live.log`.

Проверяются: health, 401 без сессии, 403 без CSRF, создание проекта,
отсутствие выдуманного дедлайна, две сессии и ACL, лобби, выбор концепции,
роли, отказ циклического плана, утверждение плана, блокировка зависимой
задачи, отчёт не завершает задачу, `ai_unavailable`, ручная критическая
проверка, snapshot/work-state, events cursor, threads/privacy, memory ACL,
artifact version conflict, skills scope, technical workspace/resync, logout.

Не проверяются: реальный GigaChat и качество ответов, браузерный E2E,
границы команд 2/6/20/50/51, конкурентные операции, backup/restore.

Если нужен ручной backend:

```bash
DATABASE_PATH="$PWD/qa/artifacts/smoke.sqlite3" \
AUTH_SECURE_COOKIE=false AI_DISABLED=true HAKO_ENABLED=false \
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

`AUTH_SECURE_COOKIE=false` нужен только для локального HTTP. На реальном
HTTPS оставляйте значение по умолчанию (`true`).

## 6. Браузерный слой

```bash
.venv/bin/python -m playwright install chromium
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python qa/harness/browser_e2e.py \
  2>&1 | tee qa/TEST_RESULTS/05_browser_e2e.log
```

Скрипт требует свободные порты **8000** и **5173**; сам поднимает uvicorn и
Vite, снимает скриншоты и сетевые ответы. Ожидание на `c24f844`: exit 0,
**7 наблюдений PASS, итоговый статус BLOCKED** — это подтверждение блокера,
а не успешный продуктовый E2E.

Причина: у frontend нет экрана входа и заголовка `X-Hakai-CSRF`; создание
проекта из UI даёт 403, тот же запрос с заголовком — 201. Также отсутствует
UI мира/Kanban. Evidence: `qa/evidence/browser/E2E_RESULT.json` и `*.png`;
лог: `qa/TEST_RESULTS/05_browser_e2e.log`.
Подробности: `qa/BROWSER_E2E_STATUS.md`.

Если порт занят:

```bash
lsof -ti tcp:8000 -sTCP:LISTEN
lsof -ti tcp:5173 -sTCP:LISTEN
# завершите именно найденные PID, не убивайте чужие процессы
```

## 7. Карта возможностей по живому OpenAPI

```bash
.venv/bin/python qa/harness/capability_map.py
```

Ожидание на `c24f844`: 277 operations; кейсы: 22 ACTUAL, 6 PARTIAL,
0 LOGICAL_ONLY, 0 ABSENT, 2 NOT_RUN (Q29/Q30). Это **наличие маршрутов**,
а не PASS; поведение и UI смотрите в `PRODUCT_ACCEPTANCE.csv` и
`DEFECTS.csv`.

## 8. Чистый прогон с нуля

```bash
rm -rf qa/artifacts/*
rm -f qa/evidence/SMOKE_LIVE.json qa/evidence/browser/*.png \
  qa/evidence/browser/E2E_RESULT.json
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest qa/harness -q
.venv/bin/python qa/harness/smoke_live.py
.venv/bin/python qa/harness/browser_e2e.py
.venv/bin/python qa/harness/capability_map.py
```

`qa/artifacts/` и временные SQLite в git не попадают. Реальные `.env`,
токены и персональные данные в командах не используются.

## 9. Критерии допуска итоговой сборки

Сборка считается готовой к демонстрации только если одновременно:

- `pytest -q` — exit 0;
- `pytest qa/harness -q` — exit 0;
- `smoke_live.py` — exit 0, все 23 проверки PASS;
- `browser_e2e.py` — 7 наблюдений PASS и подтверждённый BLOCKED **или**
  полноценный E2E после устранения D-002/D-003;
- `git diff --check` — без ошибок;
- в логах и evidence нет секретов, `.env`, реальных БД и персональных данных;
- реальные вызовы GigaChat не выполнялись без отдельного допуска
  (AUD-001 / F-05 / R-06).

## 10. Что считать доказательством

- PASS — только реальный HTTP/браузер/скрипт с сохранённым логом.
- FIXTURE/MOCK и in-process `TestClient` — подтверждение backend-маршрута,
  но не браузерного продукта.
- Пустой `actual`/`evidence` — не PASS.
- Исторический PASS не переносится на новую сборку.
- Если проверка не запускалась — `NOT RUN`, если зависит от чужого модуля —
  `BLOCKED`, если выполнена частично — `PARTIAL`.

## 11. Типовые сбои

| Симптом | Причина | Действие |
|---|---|---|
| 401 на `/api/v1/projects` в UI | нет сессии | ожидаемо без экрана входа; см. D-002 |
| 403 `csrf_rejected` при создании из UI | frontend не шлёт `X-Hakai-CSRF` | подтверждённый дефект D-002, не ошибка запуска |
| `address already in use` | занят 8000/5173 | освободить порт, повторить |
| cookie не отправляется по http | `AUTH_SECURE_COOKIE=true` | для локального HTTP выставить `false` |
| `ai_unavailable` | AI отключён или недоступен | корректный безопасный отказ, ручной режим работает |
| браузер не установлен | нет Chromium | `.venv/bin/python -m playwright install chromium` |
