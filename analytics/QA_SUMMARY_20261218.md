# QA_SUMMARY_20261218 — измеренная QA-сводка

Дата: 18.12.2026. База: `main` @ `c24f844` (ветка
`develop_local`, основной каталог репозитория). Все значения взяты из сохранённых логов и
матриц; исторические PASS с `0f2a2d7` не переносились.

## 1. Прогоны

| Прогон | Команда/тип | Результат | Файл |
|---|---|---|---|
| Полная offline-регрессия | pytest, 945 тестов | **945 passed, 1 warning**, 723.16s, exit 0 | `qa/TEST_RESULTS/01_pytest_baseline.log` |
| Frontend сборка | npm ci + tsc + vite build | OK, 1586 modules, 1.44s, exit 0 | `qa/TEST_RESULTS/02_frontend_build.log` |
| Контрактные fixtures | pytest `qa/harness`, 243 теста | **243 passed**, 0.10s, exit 0 | `qa/TEST_RESULTS/03_contract_fixtures.log` |
| Живой HTTP smoke | uvicorn + временная SQLite, 23 проверки | **23/23 PASS**, exit 0 | `qa/TEST_RESULTS/04_smoke_live.log` |
| Браузерный слой | Vite + Chromium, 7 наблюдений | **7 PASS, итог BLOCKED** | `qa/TEST_RESULTS/05_browser_e2e.log` |
| Целевой backend-retest | 31 файл HTTP-тестов, 321 тест | **321 passed, 1 warning**, 313.00s, exit 0 | `qa/TEST_RESULTS/06_backend_delivery_retest.log` |

Единственное предупреждение в pytest-прогонах — Starlette `TestClient`
deprecation (`anyio.abc.BlockingPortal`); дефектом HAKAI не является.

## 2. Доля успешных выполненных проверок

| Метрика | Расчёт | Значение |
|---|---|---|
| QA-01 offline pytest | 945 / 945 | 100% |
| QA-02 targeted HTTP retest | 321 / 321 | 100% |
| QA-03 live HTTP smoke | 23 / 23 | 100% |
| QA-04 fixture contract | 243 / 243 | 100% |
| QA-05 browser observations | 7 / 7 | 100%, но E2E статус `BLOCKED` |

Интерпретация: высокие доли означают стабильность **выполненных** проверок.
Они не означают готовность продукта: полный браузерный E2E заблокирован
D-002/D-003, реальный AI — D-009.

## 3. Приёмка и трассировка

| Матрица | PASS | PARTIAL | BLOCKED | NOT RUN | FAIL |
|---|---|---|---|---|---|
| `PRODUCT_ACCEPTANCE.csv` (30) | 3 (10,0%) | 26 (86,7%) | 1 (3,3%) | 0 | 0 |
| `REQUIREMENTS_TRACE.csv` (38) | 0 | 37 (97,4%) | 1 (2,6%) | 0 | 0 |
| `REQUIREMENTS_TRACE_P1.csv` (1) | — | — | — | 1 (DR-019) | — |
| `CAPABILITY_MAP.csv` (30 кейсов) | 22 ACTUAL / 6 PARTIAL / 2 NOT_RUN (наличие маршрутов, не PASS) | | | | |

PASS в приёмке: Q01–Q03 (живой HTTP: две сессии/ACL/лобби, путь кейс→план,
задача/отчёт/проверка). Остальные кейсы — `PARTIAL`, поскольку backend HTTP
подтверждён, но UI/браузерный путь или открытые пункты реестра не закрыты.

## 4. Дефекты

Всего 9 записей в `qa/DEFECTS.csv`:

| Статус | Кол-во | ID |
|---|---:|---|
| OPEN | 2 | D-002 (critical, Илья), D-003 (high, Илья) |
| BLOCKED (provider) | 1 | D-009 (high, Рагим) |
| PARTIAL (backend HTTP, R-03 open) | 1 | D-006 (medium, Айдар) |
| FIXED (backend HTTP), UI/ops не проверены | 5 | D-001, D-004, D-005, D-007, D-008 |

По severity: critical — 1, high — 3, medium — 5.
По владельцам: Денис — 3, Айдар — 3, Илья — 2, Рагим — 1.

Важно: «FIXED (backend HTTP)» означает подтверждённые HTTP-маршруты и
целевые тесты; это не закрывает UI-приёмку и не отменяет открытые пункты
`docs/DEFERRED_REQUIREMENTS.md`.

## 5. Готовность к демонстрации

| Область | Статус | Обоснование |
|---|---|---|
| Backend-путь и безопасность API | ГОТОВ к демо | 945 + 321 + 23/23 PASS |
| Сборка frontend | ГОТОВ к демо | typecheck/build OK |
| UI-запись (auth/CSRF) | НЕ ГОТОВ | D-002, 403 из UI |
| Мир/Kanban/прогресс P0 | НЕ ГОТОВ | D-003 |
| Полный браузерный E2E Q30 | BLOCKED | D-002/D-003 |
| Реальный AI и качество Hako | NOT RUN | D-009, провайдер не допущен |
| Открытые пункты R-01/R-03 | PARTIAL | реестр DR |

Итог: продукт пригоден для **ограниченного backend-демо** с честным
разделением «API подтверждён / UI не подключён / реальный AI не проверен».
Полная продуктовая приёмка MVP не закрыта.

## 6. Машиночитаемая статистика

См. `analytics/DEFECT_STATS.csv`. Файл сгенерирован из `qa/DEFECTS.csv`;
при изменении дефектов его нужно пересобрать, чтобы не расходились числа.
