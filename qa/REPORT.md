# REPORT — Product Analyst + QA (Андре) — 12.12.2026

## База, HEAD, ветка, чистота дерева

- База продукта: `0f2a2d7cd854813fc4fbee1268580b13c4d5d797`
  (`Document BE-009.2D acceptance and deferred requirements`).
- Ветка: `develop_local` (копия `codex/hako-core-be0091`).
- HEAD поставки: см. `HEAD_AT_PACKAGING.txt` в ZIP и `git rev-parse HEAD`;
  последний доказательный коммит до delivery-документов — `65ac238`.
- Рабочее дерево: чистое до упаковки; все QA-файлы закоммичены.
- Upstream: `origin/codex/hako-core-be0091`; push/merge не выполнялись.
- Handoff-пакет: `HAKAI_ANDRE_FINAL_HANDOFF_20261212/` (исключён через
  `.git/info/exclude`), `check_package.py` → OK.

## Среда

- macOS 27.2.1 arm64, Python 3.12.0 (`.venv`, pip 26.3.1),
  Node v26.15.0, npm 11.21.3.
- `backend/requirements-dev.txt` установлен, `pip check` OK.
- Playwright 1.66.0 + Chromium для браузерного слоя
  (`qa/requirements-qa.txt`, не продуктовая зависимость).
- Реальный AI выключен: `AI_DISABLED=true`, `HAKO_ENABLED=false`,
  провайдерских ключей нет.

## Сделано (IDs требований, файлы, коммиты)

| ID | Результат | Файлы | Коммит |
|---|---|---|---|
| Q01 Traceability | 38 строк P0-A/P0-B + DR-001…018 + R-01/02/03/06/F-05; DR-019 отдельно | `qa/REQUIREMENTS_TRACE.csv`, `qa/REQUIREMENTS_TRACE_P1.csv`, `qa/harness/build_trace.py` | `7e75c08` |
| Q02 Сквозные пути | 30 кейсов, actual/evidence; живой HTTP-путь соло-тимлида подтверждён, остальные размечены | `qa/PRODUCT_ACCEPTANCE.csv`, `qa/evidence/SMOKE_LIVE.json` | `4531483` |
| Q03 Новые решения | 10 synthetic fixtures / 59 кейсов; голосование, owner bypass, версии, mentor scope, disputes, canonical, private, data rights, AI unavailable | `qa/fixtures/synthetic/*.json`, `qa/evidence/FIXTURE_COVERAGE.csv` | `d4b1663` |
| Q04 Hako quality | Слепой протокол, 8 измерений, gate-проверки, T-ID, P01–P12; статус `NOT RUN`, баллов нет | `qa/HAKO_QUALITY_RUBRIC.md` | `65ac238` |
| Q05 UX | Наблюдения по loading/error/retry, motion, quotas, severity, mini, world, stale, mobile/a11y | `qa/UX_FINDINGS.md` | delivery docs |
| Q06 Сдача | Runbook, integration gate, browser status, defects, отчёт, ZIP | `qa/RUNBOOK.md`, `qa/INTEGRATION.md`, `qa/DEFECTS.csv`, `qa/BROWSER_E2E_STATUS.md`, `qa/REPORT.md` | delivery docs |

Дополнительно: WP0 baseline (`2007577`), WP1 capability map (`2007577`),
WP4 live smoke (`4531483`), WP6 browser evidence (`65ac238`).
Всего в поставке 55+ файлов, ~6 150 строк QA-кода/данных/документов;
backend/frontend не изменялись.

## Не сделано / PARTIAL / BLOCKED / NOT RUN

- `REQUIREMENTS_TRACE.csv`: 11 `PARTIAL`, 1 `BLOCKED`, 26 `NOT RUN`, 0 `PASS`.
  Причина: трассировка фиксирует требования, а не дублирует smoke; PASS
  относится к конкретным acceptance-кейсам.
- `PRODUCT_ACCEPTANCE.csv`: 3 `PASS` (Q01–Q03), 4 `PARTIAL`
  (Q04 AI unavailable, Q25 snapshot/motion, Q26 соло-проект, Q28
  контракт/resync), 1 `BLOCKED` (Q30 браузерный путь), 22 `NOT RUN`.
- `REQUIREMENTS_TRACE_P1.csv`: DR-019 — `NOT RUN`.
- Q04 (качество Hako): `NOT RUN`; реальные вызовы запрещены
  (AUD-001 / F-05 / R-06).
- Q05 UX: подтверждены только отдельные состояния оболочки; полный UI
  Hako отсутствует (`BLOCKED`/`PARTIAL`).
- Q06: браузерный E2E — `BLOCKED` из-за D-002; Q29 (backup/restore) —
  `NOT RUN`; Q30 (полный путь после merge) — `BLOCKED` тем же D-002.
- Не проверялись: границы команд 2/6/20/50/51, конкурентные операции,
  backup/restore, реальная модель, мобильная вёрстка, axe/доступность,
  visual regression.
- D-001/004/005/006/007/008 — утверждённые отложенные DR, а не свежие
  регрессии; статус `OPEN (approved deferral)`.

## Контракты: старый → новый, logical mapping, совместимость

- Изменений API нет: old = new. Поставка аддитивная, только `qa/**`.
- `docs/OPENAPI_BE-009.2D.json` — 128 paths / 152 operations / 253 schemas;
  пакетная копия байт-идентична.
- Проверены инварианты: `/api/v1`, cookie `hakai_session` (dev/http) и
  `__Host-hakai_session` (prod/https), `X-Hakai-CSRF: 1` для небезопасных
  методов, error envelope `{"error":{"code","message"}}`, создание проекта
  с `event_version: 0` и пустыми полями события (не `event: null`).
- Logical mapping есть только для ещё не реализованных DR-маршрутов
  (`governance.*`, `mentor.*`, `group.*`, `package.*`, `data.*`, `defense.*`);
  они помечены `LOGICAL_ONLY`/`NOT RUN`, а не как HTTP.
- Совместимость: frontend проксирует `/api` на `127.0.0.1:8000`; QA harness
  использует те же контракты, что и продукт.

## Тесты

| # | Команда | Дата | Exit | Результат | Тип | Лог |
|---|---|---|---|---|---|---|
| 01 | `.venv/bin/python -m pytest -q` | 11.12 23:35 | 0 | 444 passed, 1 warning, 152.80s | offline | `qa/TEST_RESULTS/01_pytest_baseline.log` |
| 02 | `cd frontend && npm ci && npm run typecheck && npm run build` | 11.12 23:35 | 0 | typecheck OK; 1586 modules, 884 ms | offline | `qa/TEST_RESULTS/02_frontend_build.log` |
| 03 | `.venv/bin/python -m pytest qa/harness -q` | 12.12 09:08 | 0 | 243 passed | fixture | `qa/TEST_RESULTS/03_contract_fixtures.log` |
| 04 | `.venv/bin/python qa/harness/smoke_live.py` | 12.12 09:20 | 0 | 23 checks PASS | live HTTP | `qa/TEST_RESULTS/04_smoke_live.log` |
| 05 | `.venv/bin/python qa/harness/browser_e2e.py` | 12.12 09:20 | 0 | 7 observations PASS; status `BLOCKED` | browser | `qa/TEST_RESULTS/05_browser_e2e.log` |
| — | реальный GigaChat | — | — | `NOT RUN` (запрещён) | provider | — |

Рядом с каждым логом лежит `.meta.txt` с командой, датой, exit code и типом.
`exit 0` у браузерного скрипта означает «эксперимент вокруг блокера
завершён», а не «продуктовый E2E пройден».

## Безопасность

- `git diff --check` — без ошибок после нормализации CSV к LF.
- Локальный secret scan (regex: private key, AWS key, Bearer/Authorization,
  api_key/secret/password/token, длинный hex): реальных секретов нет.
  Совпадения по 64-символьным hex — это контрольные суммы SHA-256 в
  `SHA256SUMS.txt`, а не ключи. Тестовые пароли в harness переименованы в
  `PASSPHRASE` и не дают доступа к внешним сервисам.
- В поставке нет `.env`, токенов, реальных БД, `node_modules`, `.venv`,
  `.git`, персональных чатов и сырых секретов в логах.
- ACL подтверждён живьём: 401 без сессии, 403 без CSRF/чужой роли, 404 на
  чужой проект, private/mentor threads недоступны.
- Real AI gate: `AI_DISABLED=true`; `ai_unavailable` — безопасный отказ,
  ручной режим продолжает работу. Реальные вызовы не выполнялись.
- Данные в fixtures синтетические; регистрационные имена и пароли — QA-only.

## Инструкция воспроизведения с чистой базы

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
.venv/bin/pip install -r qa/requirements-qa.txt
(cd frontend && npm ci)

.venv/bin/python -m pytest -q
.venv/bin/python -m pytest qa/harness -q
.venv/bin/python qa/harness/smoke_live.py
.venv/bin/python -m playwright install chromium
.venv/bin/python qa/harness/browser_e2e.py
```

Подробности, ожидаемые результаты и типовые сбои —
`qa/RUNBOOK.md`. Порядок применения патча и gate — `qa/INTEGRATION.md`.

## Риски и что проверять после merge

1. **D-002 (critical):** UI не логинится и не шлёт `X-Hakai-CSRF`; любая
   запись из UI → 403. Это блокирует Q30.
2. **D-003 (high):** нет мира/Kanban/прогресса P0; визуальная приёмка
   невозможна.
3. **D-009 (high):** реальное качество и безопасность модели не проверены;
   нельзя публично заявлять качество ответов.
4. **UX-11:** UI грузит только `idea`/`canvas`; план/задачи/прогресс могут
   выглядеть пустыми при непустом сервере.
5. **Отложенные DR:** D-001/004/005/006/007/008 не считать реализованными.
6. После merge обязательно перезапустить smoke и browser на новом SHA;
   исторические PASS не переносить.
7. Проверить, что в merged diff нет backend/frontend-правок от QA и нет
   секретов.

## Требуемый порядок применения patch; пересечения

1. Чистая ветка от `0f2a2d7` (не `main`, не старая история).
2. `git cherry-pick 768d012..<QA_TIP>` или `git apply --3way change.patch`.
3. Убедиться, что diff — только `qa/**` и документы.
4. Прогнать `qa/RUNBOOK.md` на merged SHA.
5. Обновить evidence и `SHA256SUMS.txt`; только затем отчёт.

Пересечения: возможны только в `qa/` (если параллельно добавлялись QA-файлы)
и в `docs/` (если менялась спецификация). Продуктовые файлы не пересекаются.

## Публичные утверждения

- Подтверждено: offline-регрессия 444 passed; frontend собирается; живой
  HTTP-путь соло-тимлида 23/23; ACL/CSRF/401/403/404; версии артефактов и
  technical workspace; соло-проект без выдуманного дедлайна; AI unavailable
  → ручной режим; reduced motion отключает анимации.
- Не подтверждено и не заявляется: качество реальной модели, полный
  браузерный E2E, мир/Kanban, голосование/группы/пакеты/экспорт,
  backup/restore, нагрузочные границы.
- Fake/MOCK не выдаются за real. Всё непроверенное явно помечено
  `NOT RUN`/`BLOCKED`/`PARTIAL`.
