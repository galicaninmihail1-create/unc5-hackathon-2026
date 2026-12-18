# CHANGED_FILES — исторический состав поставки 12.12.2026

> Актуальные изменения от 18.12.2026 на базе `main` @ `c24f844` описаны в
> `qa/REPORT.md`, `qa/README.md` и `qa/TEST_RESULTS/`. Этот файл сохранён как
> описание исторической поставки на `0f2a2d7`.

Дата: 12.12.2026. База: `0f2a2d7` (BE-009.2D).
Ветка: `develop_local`. Изменения только в `qa/`; backend, frontend и
`docs/` не тронуты.

## 1. Коммиты

| Коммит | Содержание |
|---|---|
| `768d012` | QA workspace skeleton |
| `2007577` | WP0 baseline + WP1 capability map |
| `7e75c08` | WP2 traceability (P0-A/P0-B, DR, R, F-05) |
| `d4b1663` | WP3 synthetic fixtures + contract-shape harness |
| `4531483` | WP4 live HTTP smoke + evidence |
| `65ac238` | WP5 defects + quality rubric + WP6 browser blocker evidence |
| `1763930` | delivery docs: RUNBOOK, UX_FINDINGS, INTEGRATION, REPORT, CHANGED_FILES, OPEN_ISSUES |
| `70ef9f7` | secret-scan wording in REPORT |
| `cc78d82` | extended live smoke (artifacts, skills, technical workspace) + browser motion/mobile evidence |
| `32b2bdc` | extended evidence head in BASE_AND_HEAD |

Точный tip: `git rev-parse HEAD` / `HEAD_AT_PACKAGING.txt` в ZIP.
Продуктовый HEAD под тестом — `0f2a2d7`.

## 2. Документы приёмки

| Файл | Назначение |
|---|---|
| `qa/README.md` | навигация по QA-поставке, статусы, правила доказательств |
| `qa/BASE_AND_HEAD.txt` | база, ветка, среда, API baseline, ограничения |
| `qa/REQUIREMENTS_TRACE.csv` | Q01: 38 строк P0-A/P0-B, DR-001…018, R-01/02/03/06, F-05 |
| `qa/REQUIREMENTS_TRACE_P1.csv` | Q01: DR-019 отдельно (P1) |
| `qa/PRODUCT_ACCEPTANCE.csv` | Q02/Q03/Q06: 30 кейсов с actual/evidence |
| `qa/DEFECTS.csv` | D-001…D-009, owner/severity/steps/status |
| `qa/HAKO_QUALITY_RUBRIC.md` | Q04: слепой протокол, 8 измерений, gate, T-ID |
| `qa/BROWSER_E2E_STATUS.md` | Q06: статус браузерных проверок и причина BLOCKED |
| `qa/UX_FINDINGS.md` | Q05: 12 наблюдений по интерфейсу |
| `qa/RUNBOOK.md` | воспроизведение smoke на итоговой сборке |
| `qa/INTEGRATION.md` | контракты, зависимости, gate и риски merge |
| `qa/REPORT.md` | итоговый отчёт по шаблону 04_REPORT_TEMPLATE |
| `qa/OPEN_ISSUES.md` | остаток, владельцы, что нужно для снятия |
| `SHA256SUMS.txt` | контрольные суммы файлов в корне ZIP (генерируется при упаковке) |

## 3. Harness

| Файл | Назначение |
|---|---|
| `qa/harness/capability_map.py` | строит карту 99 операций/кейсов и runtime probe |
| `qa/harness/build_trace.py` | воспроизводимо собирает trace CSV |
| `qa/harness/test_contract_shapes.py` | 243 проверки формы operations/fixtures |
| `qa/harness/smoke_live.py` | 20 живых HTTP-проверок на временной SQLite |
| `qa/harness/browser_e2e.py` | Chromium-эксперимент: 401, 200, 403, 201 |
| `qa/requirements-qa.txt` | QA-зависимости (Playwright), не продукт |

## 4. Fixtures

| Файл | Кейсов |
|---|---|
| `qa/fixtures/synthetic/governance.json` | 9 |
| `qa/fixtures/synthetic/groups.json` | 12 |
| `qa/fixtures/synthetic/disputes.json` | 7 |
| `qa/fixtures/synthetic/canonical_problem.json` | 5 |
| `qa/fixtures/synthetic/mini_dialogue.json` | 4 |
| `qa/fixtures/synthetic/mentor_scope.json` | 5 |
| `qa/fixtures/synthetic/packages.json` | 6 |
| `qa/fixtures/synthetic/data_rights.json` | 6 |
| `qa/fixtures/synthetic/ai_unavailable.json` | 3 |
| `qa/fixtures/synthetic/tools_profile.json` | 2 |
| `qa/fixtures/contract/*.json` | baseline/scenarios/operations/provider vectors |

Всего 10 synthetic-файлов, 59 кейсов; данные синтетические, без секретов.

## 5. Доказательства

| Файл | Содержание |
|---|---|
| `qa/evidence/SMOKE_LIVE.json` | 23 проверки, `product_base=0f2a2d7`, `status=PASS` |
| `qa/evidence/CAPABILITY_MAP.csv` | 99 строк: HTTP/LOGICAL_ONLY/ABSENT/NOT_RUN |
| `qa/evidence/CAPABILITY_MAP_SUMMARY.txt` | сводка карты |
| `qa/evidence/CAPABILITY_PROBE.txt` | runtime probe auth/CSRF |
| `qa/evidence/FIXTURE_COVERAGE.csv` | покрытие fixtures по Q-кейсам |
| `qa/evidence/browser/E2E_RESULT.json` | 7 наблюдений, `status=BLOCKED` |
| `qa/evidence/browser/01_landing.png` | landing |
| `qa/evidence/browser/02_projects_unauth.png` | 401 + «Войдите в аккаунт» |
| `qa/evidence/browser/03_projects_authenticated.png` | 200 после регистрации |
| `qa/evidence/browser/04_create_csrf_error.png` | 403 CSRF alert |
| `qa/evidence/browser/05_mobile_landing.png` | landing 390×844 без overflow |

Скриншоты обезличены, viewport 1440×960, headless Chromium.

## 6. Логи прогонов

| Файл | Тип |
|---|---|
| `qa/TEST_RESULTS/01_pytest_baseline.log` + `.meta.txt` | offline, 444 passed |
| `qa/TEST_RESULTS/02_frontend_build.log` + `.meta.txt` | offline, typecheck/build |
| `qa/TEST_RESULTS/03_contract_fixtures.log` + `.meta.txt` | fixture, 243 passed |
| `qa/TEST_RESULTS/04_smoke_live.log` + `.meta.txt` | live HTTP, 20 PASS |
| `qa/TEST_RESULTS/05_browser_e2e.log` + `.meta.txt` | browser, 7 PASS / BLOCKED |

## 7. Чего в поставке нет

- backend/ и frontend/ изменения — отсутствуют;
- `.env`, токены, реальные БД, `node_modules`, `.venv`, `.git` — отсутствуют;
- реальные вызовы GigaChat и их «результаты» — отсутствуют;
- исторические PASS, выданные за новые — отсутствуют.
