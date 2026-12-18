# QA workspace — hakai. Product Analyst + QA (Андре)

Актуализировано 18.12.2026 после объединения интеграционной ветки в `main`.
Проверка продукта — по действующему ТЗ `docs/SPECIFICATION.md` (редакция
**2.3.1**) и утверждённым решениям команды. Feature Freeze действует.

- Владелец: Андре (Product Analyst + QA).
- База продукта: `main` @ `c24f844114cc47d0488d373e950fe3fa1d0d8f0f`
  (совпадает с `origin/main` после отправки 18.12.2026).
- Рабочая ветка: `develop_local` (основной каталог репозитория).
- Код backend/frontend не изменяется: найденный дефект оформляется карточкой
  в `DEFECTS.csv`, а не правкой продукта.

## Что изменилось относительно отчёта 12.12.2026

Отчёт на базе `0f2a2d7` (BE-009.2D) сохранён в истории git как исторический.
На `c24f844` получены новые доказательства, а устаревшие статусы обновлены:

- полный offline pytest: **945 passed, 1 warning** (723.16s, exit 0);
- живой HTTP smoke: **23/23 PASS** (новый `SMOKE_LIVE.json` и лог);
- targeted backend retest: **321 passed** (гостевой вход, governance,
  ментор, группы/споры/мини-диалоги, пакеты, персональные данные, внешняя
  обработка, защита, жизненный цикл и restore);
- браузерный слой: **7 наблюдений PASS, итоговый статус BLOCKED** (D-002/D-003
  не устранены);
- реальный AI по-прежнему запрещён: `AI_DISABLED=true`, `HAKO_ENABLED=false`,
  `GIGACHAT_FREE_QUOTA_CONFIRMED=false`, ключей нет; качество Hako — `NOT RUN`;
- `docs/DEFERRED_REQUIREMENTS.md` присутствует в репозитории и используется
  как актуальный реестр остатка;
- D-001/D-004/D-005/D-007/D-008 закрыты на уровне backend HTTP и остаются
  частичными для продукта из-за отсутствующего UI; D-006 — `PARTIAL` по
  открытым пунктам R-03; D-002/D-003/D-009 остаются открытыми/заблокированными.

## Структура

| Путь | Назначение |
|---|---|
| `BASE_AND_HEAD.txt` | Зафиксированная база, ветка, среда |
| `requirements-qa.txt` | Тестовые зависимости (не продукт) |
| `REQUIREMENTS_TRACE.csv` | Q01: трассировка P0-A/P0-B, DR-*, R-*, F-05 |
| `PRODUCT_ACCEPTANCE.csv` | Q02/Q03/Q06: 30 стартовых кейсов с actual/evidence |
| `DEFECTS.csv` | Дефекты с owner/severity/steps |
| `HAKO_QUALITY_RUBRIC.md` | Q04: протокол слепой оценки качества Hako |
| `BROWSER_E2E_STATUS.md` | Q06: статус браузерных проверок и ограничения |
| `UX_FINDINGS.md` | Q05: наблюдения по интерфейсу |
| `RUNBOOK.md` | Воспроизведение проверок на актуальной сборке |
| `INTEGRATION.md` | Gate, контракты и риски интеграции |
| `REPORT.md` | Итоговый отчёт QA на 18.12.2026 |
| `OPEN_ISSUES.md` | Остаток, владельцы и вопросы команде |
| `CHANGED_FILES.md`, `SHA256SUMS.txt` | Историческое описание поставки 12.12.2026 |
| `harness/` | Скрипты и pytest-проверки QA |
| `fixtures/synthetic/` | Синтетические данные без реальных секретов |
| `evidence/` | Сырые обезличенные доказательства, `browser/` — скриншоты и логи |
| `TEST_RESULTS/` | Логи прогонов с командами и exit code |
| `artifacts/` | Временные БД и файлы прогонов (в git не попадают) |

Дополнительные материалы роли лежат вне `qa/`:
`analytics/` — методика и измеренная сводка метрик, план обратной связи;
`presentation/` — структура презентации, сценарий демо, сводка доказательств.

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
- Локальный fixture/contract harness не воспроизводит авторизацию, CSRF,
  ACL и атомарность — это проверка формы, не приёмка.
- Реальные GigaChat conversation запрещены до отдельного допуска
  (AUD-001 / F-05 / R-06). В отчёте это `NOT RUN`, а не «работает».
- Браузерный эксперимент вокруг блокера не равен browser E2E с backend.
- `TestClient`-тесты backend подтверждают HTTP-маршрут и логику в процессе;
  они не заменяют живой сетевой прогон и браузерный UI-путь.
- Секреты, `.env`, реальные БД и персональные данные не логируются
  и не попадают в поставку.

## Запуск

```bash
# backend на изолированной БД, без реального AI
DATABASE_PATH="$PWD/qa/artifacts/smoke.sqlite3" \
AUTH_SECURE_COOKIE=false AI_DISABLED=true HAKO_ENABLED=false \
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000

# продуктовая offline-регрессия (testpaths=["tests"], qa/ не затрагивается)
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python -m pytest -q

# QA harness (запускается явно, чтобы не менять счёт продукта)
.venv/bin/python -m pytest qa/harness -q

# живой HTTP smoke: сам поднимает uvicorn на временной SQLite и гасит его
AI_DISABLED=true HAKO_ENABLED=false .venv/bin/python qa/harness/smoke_live.py
# evidence: qa/evidence/SMOKE_LIVE.json, лог: qa/TEST_RESULTS/04_smoke_live.log

# браузерный слой (после установки Chromium)
.venv/bin/python -m playwright install chromium
.venv/bin/python qa/harness/browser_e2e.py
```

Именование логов в `TEST_RESULTS/`: `NN_название.log`, рядом
`NN_название.meta.txt` с командой, датой, exit code, базой и типом
(`offline` / `fixture` / `live HTTP` / `browser`). Исторический пакет
`HAKAI_QA_DELIVERY_20261212.zip` не подменяет свежие доказательства.
