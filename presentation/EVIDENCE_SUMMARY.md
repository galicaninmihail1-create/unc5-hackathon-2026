# EVIDENCE_SUMMARY — сводка доказательств для презентации

Дата: 18.12.2026. База продукта: `main` @
`c24f844114cc47d0488d373e950fe3fa1d0d8f0f`.
Все числа — из фактических прогонов; исторические PASS с `0f2a2d7` не
переносились.

## 1. Числа

| Показатель | Значение | Источник |
|---|---|---|
| Offline pytest | 945 passed, 1 warning, 723.16s | `qa/TEST_RESULTS/01_pytest_baseline.log` |
| Targeted backend retest | 321 passed, 1 warning, 313.00s | `qa/TEST_RESULTS/06_backend_delivery_retest.log` |
| Живой HTTP smoke | 23/23 PASS | `qa/evidence/SMOKE_LIVE.json`; `qa/TEST_RESULTS/04_smoke_live.log` |
| Контрактные fixtures | 243 passed | `qa/TEST_RESULTS/03_contract_fixtures.log` |
| Frontend build | tsc OK; vite 1586 modules, 1.44s | `qa/TEST_RESULTS/02_frontend_build.log` |
| Browser E2E | 7 наблюдений PASS; статус BLOCKED | `qa/evidence/browser/E2E_RESULT.json`; `qa/TEST_RESULTS/05_browser_e2e.log` |
| OpenAPI live | 230 paths / 277 operations / 407 schemas | `backend.main:app.openapi()` |
| OpenAPI compatibility | breaking_changes 0 | `PYTHONPATH=. python tests/check_openapi.py --auto-baseline --allow-dr003-nullable-dates` |
| Приёмка (30 кейсов) | 3 PASS / 26 PARTIAL / 1 BLOCKED | `qa/PRODUCT_ACCEPTANCE.csv` |
| Трассировка P0 (38) | 37 PARTIAL / 1 BLOCKED | `qa/REQUIREMENTS_TRACE.csv` |
| Дефекты (9) | 2 OPEN / 1 BLOCKED / 1 PARTIAL / 5 FIXED backend HTTP | `qa/DEFECTS.csv`; `analytics/DEFECT_STATS.csv` |

Предупреждение в pytest-прогонах — deprecation Starlette `TestClient`
(`anyio.abc.BlockingPortal`), не дефект HAKAI.

## 2. Что подтверждено

- Живой HTTP: health/401/403/CSRF, две сессии, ACL/404, приглашения и лобби,
  путь кейс→роли→концепция→паспорт→план, циклический план отклонён,
  зависимость блокирует задачу, отчёт → `review` (не `done`), ручная
  критическая проверка, `ai_unavailable`, snapshot/work-state/events,
  threads/privacy, memory ACL, artifact version conflict, skills scope,
  technical workspace/resync, logout.
- Backend HTTP-разделы: гость, governance/R-01, ментор/R-02, группы/споры/
  мини-диалоги/R-03, пакеты, персональные данные/экспорт/перенос/удаление,
  внешняя обработка, защита/подготовка, restore/tombstones, account lifecycle.
- Безопасность: 401/403/404, CSRF, ACL, приватные потоки недоступны,
  реальные секреты не использовались, `AI_DISABLED=true`.
- Статические гейты: hygiene OK, Ruff (с CI-исключениями) OK, format OK,
  OpenAPI breaking_changes 0, `git diff --check` OK.

## 3. Что НЕ подтверждено

- Реальный GigaChat, качество и безопасность ответов — `NOT RUN` (D-009).
- Полный браузерный путь Q30 — `BLOCKED` (D-002/D-003).
- UI входа, мира/Kanban, прогресса, гостя, governance, ментора, групп,
  пакетов, данных и защиты — не подключён/не проверялся.
- Открытые пункты R-01/R-02/R-03 по `docs/DEFERRED_REQUIREMENTS.md` —
  `PARTIAL`.
- Эксплуатационные retention/backup/физическое удаление, нагрузка, границы
  команд 2/6/20/50/51, axe — `NOT RUN`/`PARTIAL`.

## 4. Ссылки для жюри и команды

- Итоговый отчёт: `qa/REPORT.md`
- Аналитика: `analytics/QA_SUMMARY_20261218.md`, `analytics/METRICS.md`
- Дефекты и остаток: `qa/DEFECTS.csv`, `qa/OPEN_ISSUES.md`
- Воспроизведение: `qa/RUNBOOK.md`
- Gate и риски интеграции: `qa/INTEGRATION.md`
- Протокол качества AI: `qa/HAKO_QUALITY_RUBRIC.md`
