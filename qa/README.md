# QA workspace — hakai. Product Analyst + QA (Андре)

Проверка продукта по ТЗ 2.3 и утверждённым решениям из
`HAKAI_ANDRE_FINAL_HANDOFF_20261212/`. Здесь только данные QA, тесты, fixtures
и отчёты. Код backend/frontend не изменяется: найденный дефект оформляется
карточкой в `DEFECTS.csv`, а не правкой продукта.

- Владелец: Андре (Product Analyst + QA).
- База: `develop_local` @ `0f2a2d7` (копия `codex/hako-core-be0091`, BE-009.2D).
- Сдача: 12.12.2026 по `common/03_HANDOFF_AND_MERGE.md`.
- Feature Freeze: новые функции не добавляются, scope не расширяется.

## Структура

| Путь | Назначение |
|---|---|
| `BASE_AND_HEAD.txt` | Зафиксированная база, HEAD, среда |
| `requirements-qa.txt` | Тестовые зависимости (не продукт) |
| `REQUIREMENTS_TRACE.csv` | Q01: трассировка P0-A/P0-B, DR-*, R-*, F-05 |
| `PRODUCT_ACCEPTANCE.csv` | Q02/Q03/Q06: 30 стартовых кейсов с actual/evidence |
| `DEFECTS.csv` | Дефекты с owner/severity/steps |
| `HAKO_QUALITY_RUBRIC.md` | Q04: протокол слепой оценки качества Hako |
| `BROWSER_E2E_STATUS.md` | Q06: статус браузерных проверок и ограничения |
| `UX_FINDINGS.md` | Q05: наблюдения по интерфейсу |
| `RUNBOOK.md` | Воспроизведение smoke на чистой базе |
| `INTEGRATION.md` | Gate для интеграции Михаилом |
| `REPORT.md` | Итоговый отчёт по шаблону `04_REPORT_TEMPLATE.md` |
| `CHANGED_FILES.md`, `OPEN_ISSUES.md` | Состав поставки и остаток |
| `harness/` | Скрипты и pytest-проверки QA |
| `fixtures/synthetic/` | Синтетические данные без реальных секретов |
| `evidence/` | Сырые обезличенные доказательства, `browser/` — скриншоты и логи |
| `TEST_RESULTS/` | Логи прогонов с командами и exit code |
| `artifacts/` | Временные БД и файлы прогонов (в git не попадают) |

## Статусы

Используются только эти значения:

`PASS` — подтверждено реальным доказательством (HTTP, браузер, скрипт);
`FAIL` — воспроизводимое расхождение с ожидаемым;
`PARTIAL` — часть шагов подтверждена, остальное ограничено;
`BLOCKED` — зависимость вне зоны QA (нет маршрута, нет UI, нет допуска);
`NOT RUN` — не запускалось;
`FIXTURE` — проверен только контракт/mock, не продукт;
`MANUAL` — ручная проверка человеком без автоматизации.

Пустое `evidence` не считается PASS. Историческое PASS не переносится:
каждый результат подтверждается прогоном на этой базе.

## Правила доказательств

- `FIXTURE` и `MOCK` никогда не записываются как `PASS` продукта.
- Локальный `common/tools/fixture_server.py` не воспроизводит авторизацию,
  CSRF, ACL и атомарность — это проверка отображения, не приёмка.
- Реальные GigaChat conversation запрещены до отдельного допуска
  (AUD-001, F-05, R-06). В отчёте это `NOT RUN`, а не «работает».
- Браузерный mock не равен browser E2E с backend; статусы раздельные.
- Секреты, `.env`, реальные БД и персональные данные не логируются
  и не попадают в поставку.

## Запуск

```bash
# backend на изолированной БД, без реального AI
DATABASE_PATH="$PWD/qa/artifacts/smoke.sqlite3" \
AUTH_SECURE_COOKIE=false HAKO_ENABLED=false \
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

# продуктовая offline-регрессия (testpaths=["tests"], qa/ не затрагивается)
.venv/bin/python -m pytest -q

# QA harness (запускается явно, чтобы не менять счёт продукта)
.venv/bin/python -m pytest qa/harness -q

# живой HTTP smoke: сам поднимает uvicorn на временной SQLite и гасит его
.venv/bin/python qa/harness/smoke_live.py
# evidence: qa/evidence/SMOKE_LIVE.json, лог: qa/TEST_RESULTS/04_smoke_live.log

# браузерный слой (после установки, см. requirements-qa.txt)
.venv/bin/python -m playwright install chromium
```

Именование логов в `TEST_RESULTS/`: `NN_название.log`, рядом
`NN_название.meta.txt` с командой, датой, exit code и типом
(`offline` / `mock` / `browser` / `provider`).

## Поставка

В `HAKAI_QA_DELIVERY_20261212.zip` входят `REPORT.md`, `CHANGED_FILES.md`,
`BASE_AND_HEAD.txt`, `TEST_RESULTS/`, `OPEN_ISSUES.md`, `INTEGRATION.md`,
CSV-матрицы, fixtures/harness и `SHA256SUMS.txt`. Не входят `.venv`,
`artifacts/`, `node_modules`, SQLite, `.env` и секреты.
