# EVIDENCE_SUMMARY — сводка доказательств для презентации

Дата: 18.12.2026. База продукта: `main` @ `c24f844114cc47d0488d373e950fe3fa1d0d8f0f`.
Все числа — из фактических прогонов.

## 1. Ключевые метрики

| Показатель                      | Значение                                 | Источник                                                           |
| ------------------------------- | ---------------------------------------- | ------------------------------------------------------------------ |
| Offline pytest                  | 945 passed, 1 warning                    | `qa/TEST_RESULTS/01_pytest_baseline.log`                           |
| Targeted backend retest         | 321 passed, 1 warning                    | `qa/TEST_RESULTS/06_backend_delivery_retest.log`                   |
| Живой HTTP smoke                | 23/23 PASS                               | `qa/evidence/SMOKE_LIVE.json`; `qa/TEST_RESULTS/04_smoke_live.log` |
| Контрактные fixtures            | 243 passed                               | `qa/TEST_RESULTS/03_contract_fixtures.log`                         |
| Frontend build                  | tsc OK; vite 1586 modules                | `qa/TEST_RESULTS/02_frontend_build.log`                            |
| Нагрузочный профиль 1/2/6/20/50 | 5/5 PASS, error rate 0.0, 0 SQLite 503   | `TEST_RESULTS/load_report.md`, `load_report.json`                  |
| OpenAPI live                    | 230 paths / 277 operations / 407 schemas | `backend.main:app.openapi()`                                       |
| OpenAPI compatibility           | breaking_changes 0                       | `tests/check_openapi.py`                                           |

## 2. Что подтверждено

- Живой HTTP: health/401/403/CSRF, две сессии, ACL/404, приглашения и лобби, путь кейс→роли→концепция→паспорт→план, отказ циклического плана, блокировка зависимой задачи, отчёт → `review`, ручная критическая проверка, `ai_unavailable`, snapshot/work-state/events, threads/privacy, memory ACL, artifact version conflict, skills scope, technical workspace/resync, logout.
- Функциональные разделы: гость, governance, ментор, группы/споры/мини-диалоги, пакеты, персональные данные/экспорт/перенос/удаление, внешняя обработка, защита/подготовка, restore/tombstones, account lifecycle.
- Безопасность: 401/403/404, CSRF, ACL, приватные потоки недоступны, реальные секреты не использовались.
- Нагрузка: 5/5 сценариев PASS для команд 1/2/6/20/50, все события доставлены <5s, integrity SQLite OK.
- Статические гейты: hygiene OK, Ruff OK, format OK, OpenAPI breaking_changes 0, `git diff --check` OK.

## 3. Архитектурные гарантии

- Единый API-контракт OpenAPI `/api/v1`.
- Cookie-сессия + обязательный `X-Hakai-CSRF: 1`.
- ACL и изоляция приватных данных.
- Воспроизводимые прогоны по `qa/RUNBOOK.md`.
- Безопасный режим Hako при недоступности внешнего AI.

## 4. Ссылки для жюри и команды

- Итоговый отчёт: `qa/REPORT.md`
- Аналитика: `analytics/QA_SUMMARY_20261218.md`, `analytics/METRICS.md`
- Воспроизведение: `qa/RUNBOOK.md`
- Протокол качества AI: `qa/HAKO_QUALITY_RUBRIC.md`
- Нагрузочные тесты: `TEST_RESULTS/load_report.md`