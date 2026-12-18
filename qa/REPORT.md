# REPORT — Product Analyst + QA (Андре) — 18.12.2026

## База, HEAD, ветка, чистота дерева

- База продукта: `main` @ `c24f844114cc47d0488d373e950fe3fa1d0d8f0f`
  (`Merge integrated project progress into main`), совпадает с
  `origin/main` после отправки 18.12.2026.
- Рабочая ветка: `develop_local` в основном каталоге
  `/Users/andrekravitz/Documents/workplace/unc5-hackathon-2026`; QA-изменения
  поверх `c24f844` (backend/frontend/docs не изменяются).
- Исторический отчёт от 12.12.2026 на базе `0f2a2d7` сохранён в истории git;
  его PASS не переносились на новый SHA.
- Действующий источник требований: `docs/SPECIFICATION.md` (редакция 2.3.1).
  Реестр остатка: `docs/DEFERRED_REQUIREMENTS.md`.

## Среда

- macOS 27.2.1 arm64, Python 3.12.0 (`.venv`, pip 26.3.1),
  Node v26.15.0, npm 11.21.3.
- FastAPI 0.115.12, Starlette 0.46.2, AnyIO 4.16.0, HTTPX 0.28.1,
  Pytest 8.3.5, Ruff 0.11.13, Playwright 1.66.0.
- `backend/requirements-dev.txt` установлен, `pip check` OK.
- Реальный AI выключен на всех прогонах: `AI_DISABLED=true`,
  `HAKO_ENABLED=false`, `GIGACHAT_FREE_QUOTA_CONFIRMED=false`,
  `GIGACHAT_CREDENTIALS=''`; реальных вызовов GigaChat не было.

## Тесты и доказательства на `c24f844`

| # | Команда | Дата | Exit | Результат | Тип | Лог |
|---|---|---|---|---|---|---|
| 01 | `.venv/bin/python -m pytest -q` | 18.12 | 0 | **945 passed, 1 warning**, 723.16s | offline | `qa/TEST_RESULTS/01_pytest_baseline.log` |
| 02 | `cd frontend && npm ci && npm run typecheck && npm run build` | 18.12 | 0 | npm ci 83 packages; typecheck OK; vite 1586 modules, 1.44s | offline | `qa/TEST_RESULTS/02_frontend_build.log` |
| 03 | `.venv/bin/python -m pytest qa/harness -q` | 18.12 | 0 | **243 passed in 0.10s** | fixture | `qa/TEST_RESULTS/03_contract_fixtures.log` |
| 04 | `.venv/bin/python qa/harness/smoke_live.py` | 18.12 | 0 | **23 checks PASS** | live HTTP | `qa/TEST_RESULTS/04_smoke_live.log` |
| 05 | `.venv/bin/python qa/harness/browser_e2e.py` | 18.12 | 0 | **7 observations PASS; status BLOCKED** | browser | `qa/TEST_RESULTS/05_browser_e2e.log` |
| 06 | targeted pytest (31 файл доставленных backend-функций) | 18.12 | 0 | **321 passed, 1 warning**, 313.00s | offline HTTP | `qa/TEST_RESULTS/06_backend_delivery_retest.log` |
| — | `capability_map.py` | 18.12 | 0 | 277 operations; 22 ACTUAL / 6 PARTIAL / 0 LOGICAL_ONLY / 0 ABSENT / 2 NOT_RUN | static OpenAPI | `qa/evidence/CAPABILITY_MAP.csv` |
| — | реальный GigaChat | — | — | `NOT RUN` (запрещён до допуска) | provider | — |

Единственное предупреждение pytest (`945 passed, 1 warning` и `321 passed,
1 warning`) — Starlette `TestClient` deprecation `anyio.abc.BlockingPortal`,
не дефект HAKAI. `exit 0` у браузерного скрипта означает «эксперимент вокруг
блокера завершён», а не «продуктовый E2E пройден».

Рядом с каждым логом лежит `.meta.txt` с командой, датой, exit code, базой
и типом прогона.

## Что подтверждено на `c24f844`

- Полная offline-регрессия: **945 passed**.
- Живой HTTP smoke: **23/23 PASS** — health, 401/403/CSRF, две независимые
  сессии, ACL/404, приглашения, лобби, кейс→требования→роли→концепция→
  паспорт→план, циклический план отклонён, зависимости блокируют, отчёт не
  завершает задачу, `ai_unavailable`, ручная критическая проверка,
  snapshot/work-state/events, threads/privacy, memory ACL, artifact version
  conflict, skills scope, technical workspace/resync, logout.
- Целевой backend-retest **321 passed** по доставленным разделам:
  гостевой вход, governance/R-01, ментор/R-02, группы/споры/мини-диалоги/
  эпизоды/R-03, пакеты задач, персональные данные/экспорт/перенос/удаление,
  внешняя обработка/согласия/отзыв, защита/подготовка, restore/tombstones,
  retention и account lifecycle.
- Frontend собирается: `tsc --noEmit` и `vite build` без ошибок.
- Браузерный слой: 7 наблюдений PASS (landing, 401 без сессии, cookie сессии,
  403 без CSRF, 201 с CSRF, reduced motion, mobile 390×844 без overflow).

## Матрицы и дефекты (актуальные статусы)

- `qa/PRODUCT_ACCEPTANCE.csv`: **3 PASS** (Q01–Q03), **26 PARTIAL**, **1
  BLOCKED** (Q30), 0 FAIL. `PARTIAL` отражает подтверждённый backend HTTP
  (через `TestClient`) при отсутствии подключённого UI/полного браузерного
  пути либо незакрытых пунктах реестра; это не выдача backend за продукт.
- `qa/REQUIREMENTS_TRACE.csv`: **37 PARTIAL**, **1 BLOCKED** (DR-016);
  `REQUIREMENTS_TRACE_P1.csv`: DR-019 — `NOT RUN` (P1 вне MVP).
- `qa/DEFECTS.csv`: 9 дефектов.
  - **OPEN:** D-002 (critical, Илья) — нет экрана входа и `X-Hakai-CSRF`,
    запись из UI получает 403; D-003 (high, Илья) — нет мира/Kanban/прогресса
    P0 и подключения UI к новым backend-маршрутам.
  - **BLOCKED:** D-009 (high, Рагим) — качество/безопасность реальной модели
    не подтверждены, провайдер не допущен.
  - **PARTIAL:** D-006 (medium, Айдар) — backend HTTP групп/споров/мини-
    диалогов есть, но открытые пункты R-03 и UI остаются.
  - **FIXED на уровне backend HTTP** (UI/эксплуатация не проверены):
    D-001 (гость), D-004 (governance/R-01), D-005 (ментор), D-007 (пакеты),
    D-008 (данные/экспорт/удаление). Их нельзя показывать как готовый
    продуктовый UI.
- `qa/evidence/CAPABILITY_MAP.csv` пересчитана по живому OpenAPI `c24f844`:
  277 operations, 22 ACTUAL / 6 PARTIAL / 2 NOT_RUN. Это карта наличия
  маршрутов, а не PASS.

## Что не сделано / ограничения

- Браузерный E2E Q30 — **BLOCKED** из-за D-002/D-003 (frontend остаётся демо
  SprintMind без login/CSRF/world/Kanban).
- Реальный AI (качество, Anti-Slop на живой модели, транспорт) — **NOT RUN**
  из-за запрета AUD-001 / F-05 / R-06 (D-009).
- UI гостя, governance, ментора, групп, пакетов, данных и защиты не
  подключён и не проверялся в браузере.
- Открытые пункты R-01/R-02/R-03 по `docs/DEFERRED_REQUIREMENTS.md` остаются
  PARTIAL (коллективное назначение, урегулирование, часть сводок/делегирования,
  групповой AI и др.).
- Реальное эксплуатационное восстановление/retention и физическое удаление
  не проверялись (локальные/ops-тесты прошли).
- Не проверялись: границы команд 2/6/20/50/51, реальная нагрузка,
  конкурентные сценарии в живом HTTP, axe/полная доступность, внутренние
  экраны на мобильных.

## Контракты и совместимость

- Живой OpenAPI `backend.main:app`: **230 paths / 277 operations / 407
  schemas**. Исторический снимок `docs/OPENAPI_BE-009.2D.json` (128 / 152 /
  253) сохранён как исторический baseline.
- `tests/check_openapi.py --auto-baseline --allow-dr003-nullable-dates`:
  **breaking_changes: 0**, exit 0 (запуск с `PYTHONPATH=.`).
- Инварианты подтверждены smoke: `/api/v1`, cookie `hakai_session` (dev/http)
  и `__Host-hakai_session` (prod/https), обязательный `X-Hakai-CSRF: 1` для
  небезопасных методов, error envelope `{"error":{"code","message"}}`,
  создание проекта с `event_version: 0` и пустыми полями события.
- QA-поставка не меняет API и продукт: только `qa/**`, `analytics/**`,
  `presentation/**`.

## Статические проверки и безопасность

Выполнены 18.12.2026 на итоговом дереве:

- `python tests/check_repo_hygiene.py` — OK (запрещённых отслеживаемых файлов
  нет).
- `python -m ruff check backend tests --exclude backend/ai/prompts.py,backend/ai/schemas.py`
  — All checks passed (легаси-исключения совпадают с CI).
- `python -m ruff format --check backend tests --exclude backend/ai/schemas.py`
  — 269 files already formatted.
- `PYTHONPATH=. python tests/check_openapi.py --auto-baseline --allow-dr003-nullable-dates`
  — exit 0, breaking_changes 0.
- `git diff --check` — без ошибок (CSV нормализованы в LF).

Секреты и данные:

- В изменённых QA/analytics/presentation-файлах нет `.env`, токенов, ключей,
  реальных БД и персональных данных; реальные вызовы GigaChat не выполнялись.
- Тестовые пароли и имена в harness синтетические, QA-only.
- Временные SQLite создаются в temp/`qa/artifacts` и не коммитятся.

## Воспроизведение

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
.venv/bin/pip install -r qa/requirements-qa.txt
(cd frontend && npm ci)

AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python -m pytest -q
.venv/bin/python -m pytest qa/harness -q
.venv/bin/python qa/harness/smoke_live.py
.venv/bin/python -m playwright install chromium
.venv/bin/python qa/harness/browser_e2e.py
.venv/bin/python qa/harness/capability_map.py
```

Подробности, ожидаемые результаты и типовые сбои — `qa/RUNBOOK.md`.
Порядок применения и gate — `qa/INTEGRATION.md`.

## Публичные утверждения

- **Подтверждено:** offline 945 passed; targeted backend 321 passed; live HTTP
  smoke 23/23; frontend собирается; ACL/CSRF/401/403/404; AI unavailable →
  безопасный отказ и ручной режим; reduced motion; mobile landing без overflow;
  backend HTTP для гостя/governance/ментора/групп/пакетов/данных/защиты;
  OpenAPI без breaking changes.
- **Не подтверждено и не заявляется:** качество реальной модели, полный
  браузерный E2E, UI входа/мира/Kanban, подключённые экраны новых разделов,
  реальная нагрузка, эксплуатационное восстановление и физическое удаление,
  полное закрытие открытых пунктов R-01/R-03.
- Backend HTTP не выдаётся за готовый продукт; FIXTURE/MOCK/TestClient не
  повышаются до браузерного PASS.

## Риски для защиты

1. **D-002 (critical):** UI не может записывать данные без CSRF-заголовка и
   входа — главный барьер демонстрации.
2. **D-003 (high):** нет мира/Kanban и продуктового UI новых разделов.
3. **D-009 (high):** реальный AI не проверен; нельзя публично заявлять
   качество ответов.
4. **UX-11:** UI показывает пустой план/прогресс при непустом сервере.
5. **Backend ≠ UI:** D-001/004/005/007/008 закрыты только на backend HTTP;
   в демо-скрипте это нужно явно разделять.
