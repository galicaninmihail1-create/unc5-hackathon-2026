# INTEGRATION — контракты, зависимости и gate для объединения

Дата: 12.12.2026. Автор: Андре (Product Analyst + QA).
База: `0f2a2d7` (BE-009.2D, `codex/hako-core-be0091`).
Ветка поставки: `develop_local`.

## 1. Что именно меняет эта поставка

Поставка **не меняет backend и frontend**. Все изменения — QA-артефакты в
каталоге `qa/`: матрицы, fixtures, harness, доказательства, отчёты.

| Тип | Файлы | Влияние на продукт |
|---|---|---|
| Матрицы | `REQUIREMENTS_TRACE.csv`, `REQUIREMENTS_TRACE_P1.csv`, `PRODUCT_ACCEPTANCE.csv` | нет |
| Дефекты/качество | `DEFECTS.csv`, `HAKO_QUALITY_RUBRIC.md`, `BROWSER_E2E_STATUS.md`, `UX_FINDINGS.md` | нет |
| Harness | `qa/harness/*.py` | запускается только вручную, не входит в `testpaths` |
| Fixtures | `qa/fixtures/**` | синтетика, без реальных данных |
| Доказательства | `qa/evidence/**`, `qa/TEST_RESULTS/**` | обезличенные логи и скриншоты |
| Документы | `RUNBOOK.md`, `INTEGRATION.md`, `REPORT.md`, `OPEN_ISSUES.md`, `CHANGED_FILES.md`, `SHA256SUMS.txt` | нет |

Контракты API не менялись: старый → новый отсутствует, logical mapping не
требуется. Это аддитивная поставка поверх замороженной базы.

## 2. Точные контракты, на которые опираются проверки

Источник: `docs/OPENAPI_BE-009.2D.json` — 128 paths, 152 operations,
253 schemas. Пакетная копия байт-идентична репозиторной.

| Контракт | Факт | Где проверено |
|---|---|---|
| Base path | `/api/v1` | `qa/evidence/SMOKE_LIVE.json` |
| Сезисная cookie (dev/http) | `hakai_session`, HttpOnly, SameSite=Lax, `Secure=false` при `AUTH_SECURE_COOKIE=false` | `backend/api/auth.py:23-25,109-116` |
| Сезисная cookie (prod/https) | `__Host-hakai_session`, `Secure=true` | `backend/api/auth.py:23,109-116` |
| CSRF | заголовок `X-Hakai-CSRF: 1` обязателен для POST/PUT/PATCH/DELETE; при наличии `Origin` он должен быть в `trusted_origins` | `backend/api/auth.py:74-83` |
| Ошибка | `{"error": {"code", "message", "details"?}}`; коды `authentication_required`, `csrf_rejected`, `forbidden`, `ai_unavailable` | `backend/api/models.py:410-423`; smoke |
| Создание проекта | `POST /api/v1/projects` → 201, тело `Project`: `id`, `name`, `description`, `team`, `event`, `event_version`, timestamps. Без события `event` — объект с пустыми полями, `event_version: 0`, а **не** `event: null` | `backend/api/models.py:44-65`; `SMOKE_LIVE.json#no_invented_deadline` |
| Список проектов | `GET /api/v1/projects?limit=100&offset=0` → массив; UI листает по 100 | `frontend/src/service.ts:78-84` |
| Артефакты | `GET/PUT /api/v1/projects/{id}/artifacts/{kind}`, `expected_version`; 409 при конфликте | `frontend/src/service.ts:43-51,100-112` |
| Frontend proxy | Vite проксирует `/api` на `http://127.0.0.1:8000` | `frontend/vite.config.ts` |
| Формат обмена | JSON, `Content-Type: application/json` для тела | `frontend/src/service.ts:34` |

Важно: frontend **не отправляет** `X-Hakai-CSRF` (`frontend/src/service.ts:34`)
и не имеет экрана входа. Это D-002, а не дефект QA-стенда.

## 3. Зависимости и порядок применения

1. Взять чистую интеграционную ветку от `0f2a2d7`
   (не `main`, не старую несвязанную историю).
2. Применить QA-поставку одним из способов:
   - `git cherry-pick 768d012..<QA_TIP>` — если история доступна;
   - `git apply --3way change.patch` — если передача без сети.
3. Проверить, что в diff только `qa/**` и документы; backend/frontend не
   затронуты:

   ```bash
   git diff --name-only 0f2a2d7..HEAD | grep -v '^qa/' | grep -v '^HAKAI' || true
   ```

4. Выполнить `qa/RUNBOOK.md` на объединённом SHA.
5. Заменить исторические evidence новыми; не копировать старые PASS.
6. Только после этого обновлять `REPORT.md`/`SHA256SUMS.txt` под новый SHA.

Пересечения с чужими файлами: ожидаются только в `qa/` (если кто-то добавил
свои QA-файлы) и в `docs/` (если менялась спецификация). Продуктовые файлы
не пересекаются.

## 4. Integration gate на 13.12.2026

| # | Проверка | Кто | Критерий | Доказательство |
|---|---|---|---|---|
| G-01 | D-002: экран входа и `X-Hakai-CSRF` во всех небезопасных запросах | Илья | создание проекта из UI → 201, без alert CSRF | новый `browser_e2e.py` |
| G-02 | D-003: мир/Kanban/прогресс P0 | Илья | задача видна в мире и Kanban, прогресс не 0 % при непустом плане | браузер + скриншоты |
| G-03 | Полный путь Q30 после merge | Михаил + владельцы | регистрация → проект → лобби → кейс → план → задача → отчёт → проверка | browser E2E, отдельный статус fake/provider |
| G-04 | Контракты не сломаны | Денис | `/api/v1`, cookie, CSRF, error envelope, project create | `smoke_live.py` 23/23 |
| G-05 | AI gate | Рагим | реальные вызовы только после AUD-001/F-05/R-06; `ai_unavailable` → ручной режим | протокол допуска + rubric |
| G-06 | Отложенные DR не выдают за реализованные | Айдар | D-001/004/005/006/007/008 остаются `OPEN (approved deferral)` | `DEFECTS.csv` |
| G-07 | Нет секретов и реальных данных | Андре | secret scan, нет `.env`/SQLite/токенов в diff и логах | `REPORT.md` §Безопасность |
| G-08 | Числа не выдуманы | Андре | каждый PASS имеет `actual` + `evidence`; пустое evidence не PASS | `REQUIREMENTS_TRACE.csv`, `PRODUCT_ACCEPTANCE.csv` |

## 5. Известные расхождения, которые нельзя «исправить» молча

| Расхождение | Факт | Решение |
|---|---|---|
| Версия ТЗ | `docs/SPECIFICATION.md` = R03 (2.3); текст 2.3.1 существует только в handoff | трассировка ссылается на 2.3; 2.3.1 не подменяет источник |
| Матрица AI | в репозитории 60 T-ID, в handoff предложены T01–T70 | rubric работает по 60; расхождение зафиксировано |
| DR registry | есть только в handoff, не в репозитории | ссылки на DR-* даны по handoff |
| R-01/R-02/R-03/R-06 | решения утверждены, но HTTP-маршрутов в базе нет | `PARTIAL`/`BLOCKED`, не PASS |
| F-05 | реальный провайдер не допущен | качество `NOT RUN` |

## 6. Риски после merge

- **Высокий:** D-002. Пока UI не умеет логин и CSRF, любой браузерный
  сценарий записи падает 403; Q30 остаётся `BLOCKED`.
- **Высокий:** D-003. Без мира/Kanban нельзя принять P0-визуализацию.
- **Средний:** UI загружает только `idea`/`canvas`; план, задачи и прогресс
  могут выглядеть пустыми при непустом сервере (UX-11).
- **Средний:** отложенные DR могут быть ошибочно приняты за реализованные
  на демо; сверяться с `DEFECTS.csv`.
- **Средний:** реальный AI не проверен; нельзя публично заявлять качество
  ответов.
- **Низкий:** QA-файлы могут конфликтовать, если параллельно добавлялись
  другие `qa/`-артефакты; применять точечно.

## 7. Что считается доказательством при merge

- Только новый прогон на merged SHA.
- `SMOKE_LIVE.json` с `product_base` = merged SHA.
- `E2E_RESULT.json` с новым `harness_commit`.
- Логи `TEST_RESULTS/*.log` с командами и exit code.
- FIXTURE/MOCK не повышают статус продукта.
