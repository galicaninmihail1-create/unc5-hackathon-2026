# INTEGRATION — контракты, зависимости и gate для объединения

Дата: 18.12.2026. Автор: Андре (Product Analyst + QA).
База: `main` @ `c24f844114cc47d0488d373e950fe3fa1d0d8f0f`
(совпадает с `origin/main`).
Рабочая ветка QA-изменений: `qa/andre-baseline-20261218`.

## 1. Что именно меняет эта QA-поставка

Поставка **не меняет backend и frontend**. Все изменения — QA/аналитика/
презентация: `qa/**`, `analytics/**`, `presentation/**`.

| Тип | Файлы | Влияние на продукт |
|---|---|---|
| Матрицы | `qa/REQUIREMENTS_TRACE.csv`, `qa/REQUIREMENTS_TRACE_P1.csv`, `qa/PRODUCT_ACCEPTANCE.csv` | нет |
| Дефекты/качество | `qa/DEFECTS.csv`, `qa/HAKO_QUALITY_RUBRIC.md`, `qa/BROWSER_E2E_STATUS.md`, `qa/UX_FINDINGS.md` | нет |
| Harness | `qa/harness/*.py` | запускается только вручную, не входит в `testpaths` |
| Fixtures | `qa/fixtures/**` | синтетика, без реальных данных |
| Доказательства | `qa/evidence/**`, `qa/TEST_RESULTS/**` | обезличенные логи и скриншоты |
| Документы | `qa/README.md`, `qa/RUNBOOK.md`, `qa/INTEGRATION.md`, `qa/REPORT.md`, `qa/OPEN_ISSUES.md`, `qa/UX_FINDINGS.md`, `qa/BROWSER_E2E_STATUS.md` | нет |
| Аналитика и презентация | `analytics/**`, `presentation/**` | нет |

Относительно исторической базы QA `0f2a2d7` (BE-009.2D) продукт уже
расширен до `c24f844`: живой OpenAPI содержит **230 paths / 277 operations /
407 schemas** против 128 / 152 / 253 в историческом снимке
`docs/OPENAPI_BE-009.2D.json`. Этот снимок остаётся историческим; QA
перепроверил актуальный `backend.main:app` на `c24f844`.

## 2. Точные контракты, на которые опираются проверки

| Контракт | Факт | Где проверено |
|---|---|---|
| Base path | `/api/v1` | `SMOKE_LIVE.json` |
| Сезисная cookie (dev/http) | `hakai_session`, HttpOnly, SameSite=Lax, `Secure=false` при `AUTH_SECURE_COOKIE=false` | `backend/api/auth.py`; smoke |
| Сезисная cookie (prod/https) | `__Host-hakai_session`, `Secure=true` | `backend/api/auth.py` |
| CSRF | заголовок `X-Hakai-CSRF: 1` обязателен для POST/PUT/PATCH/DELETE; при наличии `Origin` он должен быть в `trusted_origins` | `backend/api/auth.py`; smoke `csrf_required`; browser `ui_create_without_csrf` |
| Ошибка | `{"error": {"code", "message", "details"?}}`; коды `authentication_required`, `csrf_rejected`, `forbidden`, `ai_unavailable` | `backend/api/models.py`; smoke |
| Создание проекта | `POST /api/v1/projects` → 201, `event` — объект с пустыми полями, `event_version: 0`, не `event: null` | `SMOKE_LIVE.json#no_invented_deadline` |
| Список проектов | `GET /api/v1/projects?limit=100&offset=0` → массив; UI листает по 100 | `frontend/src/service.ts` |
| Артефакты | `GET/PUT /api/v1/projects/{id}/artifacts/{kind}`, `expected_version`; 409 при конфликте | `SMOKE_LIVE.json#artifact_version_conflict` |
| Новые backend-разделы | guest `/auth/guest`; governance `/governance`; mentor `/mentor/*`; discussions/disputes/mini `/discussions`, `/discussion-*`, `/mini-dialogues`; packages `/work-packages`; data `/data/*`, `/auth/account`, `/external-processing/*`; defense `/defense/*` | живой OpenAPI; `qa/evidence/CAPABILITY_MAP.csv`; `qa/TEST_RESULTS/06_backend_delivery_retest.log` |
| Frontend proxy | Vite проксирует `/api` на `http://127.0.0.1:8000` | `frontend/vite.config.ts` |
| Формат обмена | JSON, `Content-Type: application/json` для тела | `frontend/src/service.ts` |

Важно: frontend **не отправляет** `X-Hakai-CSRF` и не имеет экрана входа
(D-002). Новые backend-маршруты не подключены к UI (D-003, UX-11).

## 3. Зависимости и порядок применения

QA-поставка делается поверх `main` @ `c24f844`:

1. Взять `qa/andre-baseline-20261218` (или применить её коммиты поверх
   свежего `main`).
2. Убедиться, что diff не затрагивает `backend/**`, `frontend/**`, `docs/**`:

   ```bash
   git diff --name-only c24f844..HEAD | grep -Ev '^(qa|analytics|presentation)/' || true
   ```

3. Выполнить `qa/RUNBOOK.md` на итоговом SHA.
4. Сравнить новые evidence с ранее сохранёнными; исторические PASS не
   переносить на новый SHA.
5. Только после этого обновлять `SHA256SUMS.txt`/архив, если он нужен.

Пересечения с чужими файлами: возможны только в `qa/` (если параллельно
добавлялись QA-файлы). Продуктовые файлы не пересекаются.

## 4. Integration gate на 18.12.2026

| # | Проверка | Кто | Критерий | Статус | Доказательство |
|---|---|---|---|---|---|
| G-01 | D-002: экран входа и `X-Hakai-CSRF` во всех небезопасных запросах | Илья | создание проекта из UI → 201, без alert CSRF | **OPEN** | `qa/evidence/browser/E2E_RESULT.json#ui_create_without_csrf` |
| G-02 | D-003: мир/Kanban/прогресс P0 и подключение UI к API | Илья | задача видна в мире и Kanban, прогресс не 0 % при непустом плане | **OPEN** | `qa/DEFECTS.csv#D-003`; `qa/UX_FINDINGS.md#UX-11` |
| G-03 | Полный путь Q30 после merge | Михаил + владельцы | регистрация → проект → лобби → кейс → план → задача → отчёт → проверка | **BLOCKED** (D-002/D-003) | `qa/evidence/browser/E2E_RESULT.json` |
| G-04 | Контракты не сломаны | Денис | `/api/v1`, cookie, CSRF, error envelope, project create, 23 smoke | **PASS** | `qa/evidence/SMOKE_LIVE.json`; `qa/TEST_RESULTS/04_smoke_live.log` |
| G-05 | AI gate | Рагим | реальные вызовы только после AUD-001/F-05/R-06; `ai_unavailable` → ручной режим | **BLOCKED** (допуска нет) | `qa/DEFECTS.csv#D-009`; `qa/HAKO_QUALITY_RUBRIC.md` |
| G-06 | Backend-функции не выдаются за готовый продукт | Айдар/Илья | D-001/004/005/007/008 закрыты только как backend HTTP; D-006 и открытые пункты R-01/R-03 остаются PARTIAL; UI не подключён | **PASS (учёт)** | `qa/DEFECTS.csv`; `qa/OPEN_ISSUES.md`; `docs/DEFERRED_REQUIREMENTS.md` |
| G-07 | Нет секретов и реальных данных | Андре | secret scan, нет `.env`/SQLite/токенов в diff и логах | **PASS** (см. REPORT §Безопасность) | `qa/REPORT.md` |
| G-08 | Числа не выдуманы | Андре | каждый PASS имеет `actual` + `evidence`; пустое evidence не PASS | **PASS** | `qa/REQUIREMENTS_TRACE.csv`, `qa/PRODUCT_ACCEPTANCE.csv` |

## 5. Известные расхождения, которые нельзя «исправить» молча

| Расхождение | Факт | Решение |
|---|---|---|
| Версия ТЗ | действующий источник — `docs/SPECIFICATION.md` 2.3.1; версии 2.3 и ранее историчны | трассировка и отчёт ссылаются на 2.3.1 |
| Матрица AI | в репозитории 60 T-ID (`docs/AI_BEHAVIOR_TEST_MATRIX.md`); старый handoff упоминал T01–T70 | rubric работает по актуальному файлу; расхождение зафиксировано |
| DR registry | `docs/DEFERRED_REQUIREMENTS.md` присутствует в репозитории | ссылки на DR-* и открытые пункты — по нему |
| R-01/R-02/R-03 | HTTP-маршруты и тесты есть; полный объём решений в реестре остаётся PARTIAL | `PARTIAL`, не выдавать за полностью закрытое |
| Пакеты/гость/данные | backend HTTP реализован и покрыт тестами; UI не подключён | `PARTIAL` в приёмке; D-001/004/005/007/008 не считать UI-готовыми |
| F-05 / R-06 | реальный провайдер не допущен | качество `NOT RUN`, D-009 `BLOCKED` |
| Capability map | пересчитана 18.12.2026 по живому OpenAPI; показывает наличие маршрутов, не PASS | использовать вместе с `PRODUCT_ACCEPTANCE.csv` |

## 6. Риски после merge

- **Высокий:** D-002. Пока UI не умеет логин и CSRF, любой браузерный
  сценарий записи падает 403; Q30 остаётся `BLOCKED`.
- **Высокий:** D-003. Без мира/Kanban и подключения новых разделов нельзя
  принять P0-визуализацию и продуктовый UI.
- **Высокий:** D-009. Реальный AI не проверен; нельзя публично заявлять
  качество ответов.
- **Средний:** UI загружает только `idea`/`canvas`; план, задачи и прогресс
  могут выглядеть пустыми при непустом сервере (UX-11).
- **Средний:** можно ошибочно принять backend HTTP за готовый продукт;
  сверяться с `DEFECTS.csv`, `OPEN_ISSUES.md` и реестром DR.
- **Низкий:** QA-файлы могут конфликтовать, если параллельно добавлялись
  другие `qa/`-артефакты; применять точечно.

## 7. Что считается доказательством при merge

- Только новый прогон на итоговом SHA.
- `SMOKE_LIVE.json` с `product_base` = SHA.
- `E2E_RESULT.json` с новым `product_base`/`harness_commit`.
- Логи `TEST_RESULTS/*.log` с командами и `.meta.txt`.
- FIXTURE/MOCK и `TestClient`-тесты не повышают статус продукта до
  браузерного PASS.
