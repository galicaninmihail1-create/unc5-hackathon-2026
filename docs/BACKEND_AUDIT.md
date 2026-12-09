# hakai. — технический аудит backend

Дата: 10 декабря 2026 года, Asia/Yekaterinburg. Этап 0. Исходный код не изменялся; коммиты, push, merge и исправления не выполнялись.

## 1. Краткое резюме

**Имеющийся backend работоспособен как локальный прототип старого продукта SprintMind/УНЦ-5, но не соответствует обязательному многопользовательскому ядру hakai. 2.1.1. Переписывание с нуля не обосновано.** Сохранить FastAPI app factory, границы API/services/database/AI, SQLite-транзакции, Pydantic-контракты, защиту версий материалов и проверенные ручные сценарии. Достраивать продукт постепенно, начиная с идентичности пользователей и доступа к проектам. Основания: [main.py][main], [ProjectService][projects], [Database][store], результаты §7–9.

Фактически: **84 теста прошли**, одно предупреждение; **Ruff — 58 нарушений**, formatter требует изменений в **6 файлах**. Uvicorn запущен по HTTP с синтетической БД, OpenAPI содержит **24 операции на 15 путях**. Перезапуск сохраняет данные; ошибка отключённого ИИ не препятствует ручной работе (§7–8).

Критические разрывы P0:

- Нет аутентификации, сессий, memberships и серверных прав. Другой анонимный HTTP-клиент читает проект (`200`) и удаляет его (`204`). Проверка принадлежности задачи проекту существует, но не проверяет право пользователя на проект. [routes.py][routes], [require][projects], HTTP-проверки §7.
- `todo → done` допускается без результата и подтверждения; нет DAG, проверки переходов задач и контрольных точек. [TaskStatus/TaskCreate][models], [update_task][projects], §7.
- Только материалы имеют optimistic concurrency; изменения задач молча перезаписываются. Повторный POST с одинаковым `Idempotency-Key` создаёт разные задачи. [ArtifactWrite/TaskUpdate][models], [save_artifact/update_task][projects], §7.
- Нет кейсов и версионируемых требований, согласованного плана, состояния мира, фоновых заданий, уведомлений, личных чатов, синхронизации, минимального ментора и чек-листа сдачи. Полный состав найденных таблиц и API приведён в §5–6; детальная матрица — §9.
- GigaChat уже является провайдером по умолчанию. README и архитектурные документы всё ещё описывают OpenRouter и старые приоритеты. Нельзя считать старую документацию актуальным продуктовым контрактом. [create_app][main], [README][readme], [BACKEND.md][handoff], [MVP.md][mvp].

### Источники и пределы проверки

Запросом являются два вставленных пользователем текста; более поздний задаёт автономный полный аудит и создание этого отчёта. ТЗ и документы репозитория использованы как предмет сопоставления, а не как разрешение менять код. Противоречащие новому запросу старые приоритеты не перенесены в план P0.

Основной нормативный источник — [предоставленная Markdown-спецификация 2.1.1](</Users/qfwex/Downloads/hakai._SPECIFICATION_2.1.1(1).md>), SHA256 `eb70612d8e7a6dd3cfa31116e4d7a84a2a3b0576641991cac6cc6a2e33706640`. Из [Word-версии](</Users/qfwex/Downloads/hakai._TZ_2.1.1(1).docx>) извлечён текст; версия и названия всех 42 основных разделов совпадают. Побайтовая/смысловая идентичность документов и макет Word отдельно не сертифицировались.

Прочитаны последние сообщения «Главного чата», включая пользовательское уточнение: сейчас доступная версия GigaChat, GigaChat 4 — будущий переход. Проверены последние обсуждения подготовки backend и переданный мастер-промпт; полная история предзащиты и все прежние обсуждения не просмотрены. Другим участникам сообщения не отправлялись.

Реальных ключей не использовали. `.env` рабочих копий не читали и не копировали. В проверочных процессах загрузка dotenv отключена, окружение очищено, ключи пустые; в pytest запрещены TCP-соединения. Реальный вызов GigaChat, доступность конкретной модели/квоты, качество ответов, production-развёртывание, нагрузочное тестирование и UI-сценарий остаются **UNVERIFIED**. Успешные mock-тесты не доказывают качество модели или готовность нового продукта.

## 2. Проверенный коммит и ветка

Текущая папка чата `/Users/qfwex/Documents/ChatGPT/хакатон бэкэнд` первоначально содержала только `.git`: `No commits yet on main`, без remote и исходников. Пустая папка не принята за отсутствие реализации в GitHub. Отчёт сохраняется здесь по запросу; существующего документа аудита не найдено.

Соседняя копия `/Users/qfwex/Documents/ChatGPT/хакатон унц5 2026` прочитана без изменений: ветка `qfwex/backend-mvp`, HEAD `165c062`, рабочее дерево чистое, remote не настроен. Её `.venv/bin/python` ссылается на отсутствующий временный Python. Это отдельная локальная история импорта, описанная в [docs/BACKEND.md][handoff]; она не использована как актуальный main.

Удалённый репозиторий доступен через `git ls-remote`; обычный sandbox сначала получил DNS-ошибку, повтор с сетевым разрешением прошёл. Изолированный клон: `/private/tmp/hakai-audit-20261210`. Checkout **detached HEAD на origin/main**, проверенный коммит **`ea1508b9d55df31b12b70f02a19d5f56ad179468`**, `Update README.md`, дата коммита 5 декабря 2026, 16:59:36 +05:00. Существующие рабочие ветки и main не изменены.

| Удалённая ветка | HEAD при аудите |
|---|---|
| main / HEAD | ea1508b |
| backend_developer_2 | c3268f1 |
| develop | c3268f1 |
| feature/frontend | 3e07879 |
| feature/integration | e1e1f34 |
| qfwex/backend-mvp | 4e30ad4 |
| raspadAI | 7aed376 |

`git log origin/main..origin/qfwex/backend-mvp` и аналогичная проверка `raspadAI` не показали новых коммитов: обе ветки уже являются предками проверенного main. В нём присутствуют frontend и GigaChat, отсутствующие в старой локальной копии. Полного поведенческого аудита каждой исторической ветки не выполняли. История main включает выпуск прототипа `0450f42`, интеграционные исправления GigaChat `e1e1f34`, `d305230`, `d921b2e`.

Прочитан корневой [AGENTS.md][agents]; вложенных AGENTS.md в клоне не найдено. Старые указания OpenRouter и отложенной авторизации противоречат текущему пользовательскому решению и ТЗ. Это зафиксировано, документы не исправлялись.

## 3. Фактический технологический стек

| Компонент | Проверено |
|---|---|
| Python | Системный `python3`: 3.9.6; для аудита отдельный Python **3.12.16** из bundled runtime |
| Runtime зависимости | FastAPI 0.115.12, Pydantic 2.11.5, Uvicorn 0.34.3, HTTPX 0.28.1, python-dotenv 1.1.0, gigachat 0.2.0 |
| Dev зависимости | pytest 8.3.5, Ruff 0.11.13 |
| Хранилище | stdlib `sqlite3`, JSON в TEXT, внешние ключи, явные транзакции; ORM нет |
| Миграции | Встроенная `Database.initialize`, `PRAGMA user_version=2`, переход v1→v2; отдельного migration framework нет |
| Контракт | REST JSON `/api/v1`, Pydantic и OpenAPI; WebSocket/SSE не обнаружены |
| ИИ | Активная цепочка GigaChatProvider → GigaChatClient → SDK; старый OpenRouterProvider сохранён |
| Frontend | React 19, TypeScript ~5.8, Vite ^6.4, Tailwind ~4.1; точные установки frontend в этом аудите не проверялись |

Источники: [requirements.txt][req], [requirements-dev.txt][devreq], [pyproject.toml][pyproject], [store.py][store], [frontend/package.json][package]. Зависимости установлены без изменения manifests в `/private/tmp/hakai-audit-venv`. `pip check`: `No broken requirements found`. Полный фактический freeze — [pip-freeze.txt](/private/tmp/hakai-audit-evidence/pip-freeze.txt).

Прямые Python-зависимости закреплены `==`, транзитивного lock-файла нет. Resolver подбирал совместимый `pydantic-settings` (установлен 2.15.0); воспроизводимость всех транзитивных версий не гарантируется. Это наблюдение об установке, не заявление об уязвимости пакетов. Проверка CVE не проводилась.

## 4. Структура backend

```text
backend/
  main.py                 app factory, lifespan, ошибки, CORS, Swagger
  config.py               Settings и dotenv
  api/models.py           HTTP-схемы и часть валидации
  api/routes.py           24 HTTP-операции
  services/projects.py    проекты, материалы, задачи, спринты, встречи, прогресс
  services/coach.py       контекст, проверка и отдельное сохранение советов
  database/store.py       Repository, SQL, транзакции и миграция
  ai/provider.py          CoachProvider, GigaChatProvider, OpenRouterProvider
  ai/client.py            GigaChat SDK, JSON/schema validation, safe errors
  ai/coach.py              альтернативный AICoachService для старых этапов
  ai/schemas.py            отдельные старые AI DTO
  ai/prompts.py            методические инструкции
  static/swagger/         локальные JS/CSS Swagger UI
  requirements*.txt
tests/                    8 тестовых модулей и conftest
```

HTTP-цепочка: `routes → ProjectService/CoachService → Database/Repository`, модель вызывается через `CoachProvider`. Прямого пути записи моделью в БД не найдено. `CoachService` завершает чтение контекста до ожидания провайдера и сохраняет ответ отдельно. [routes.py][routes], [coach.py][coach], [provider.py][provider].

Альтернативный `backend/ai/coach.py:AICoachService` экспортируется через `ai/__init__.py`, но HTTP-роуты его методы не используют. Два набора AI DTO и инструкций — риск расхождения, а не доказательство двух реализованных продуктовых сценариев. [AICoachService][aicoach], [AI schemas][aischemas].

## 5. Существующая модель данных

Реальные таблицы проверены через `sqlite_master` на тестовой БД; `user_version=2`, `quick_check=ok`, `foreign_key_check=[]`.

| Таблица | Данные и связи |
|---|---|
| projects | UUID id, JSON `name`, `description`, `team[{name,role}]`, created/updated timestamps |
| tasks | id, project_id FK, sprint_id, story_id, JSON карточки; составной FK `(sprint_id,project_id)`; UNIQUE(project_id,story_id) |
| sprints | id, project_id FK, JSON плана, дат, task_ids, status, result; UNIQUE(id,project_id) |
| artifacts | PK(project_id,kind), JSON материала, version>0, updated_at; хранится только актуальная редакция |
| ceremonies | id, project_id FK, sprint_id, JSON Daily/Demo/Retro; составной FK со спринтом |
| coach_replies | id, project_id FK, JSON запроса/ответа, base_version и timestamp; автора/приватного scope нет |

Источники: [DDL][store], [Pydantic-модели][models]. Основные ограничения:

- `TeamMember` содержит только имя и текстовую роль. Нет стабильного user/member id, account/session, членства, приглашения, системных прав, навыков и доступности. `assignee` — имя; изменение команды отклоняется, если ломает текущее назначение, но процедуры выхода/передачи владения нет. [validate_team/validate_assignee/update_project][projects].
- У задачи есть title/description/priority/status/assignee/acceptance_criteria/story_id; нет deadline, effort, dependencies, reviewer, verification policy, версии, истории и результатов. `TaskStatus` содержит только todo/in_progress/review/done. [models.py][models].
- Материалы: idea, research_plan, user_research, smarter, canvas, story_map. Это данные старого продуктового процесса, а не сущности CaseVersion/Requirement/ProjectPassport/ApprovedPlan. Предыдущий JSON материала заменяется при upsert, несмотря на растущий version. [save_artifact][store], [ARTIFACT_MODELS][models].
- Все связанные записи сохраняются транзакционно; `BEGIN IMMEDIATE` сериализует записи, `foreign_keys=ON`, startup проверяет целостность и несогласованное sprint_id в JSON. Это полезная основа, но блокировка записи не обнаруживает устаревшие правки клиента. [Database][store].
- Нет таблиц кейсов, требований, графа, проверок результатов, мира, уведомлений, фоновых заданий, личных диалогов, событий и журнала решений. Основание — полный DDL и инвентаризация всех моделей/API, а не только поиск по README.

## 6. Список реализованных API

Префикс `/api/v1`. Таблица получена из фактически загруженного `/openapi.json`, сверена с [routes.py][routes]. Всего 24 операции; auth/securitySchemes отсутствуют.

| Метод | Путь |
|---|---|
| GET | `/api/v1/health` |
| GET | `/api/v1/schemas` |
| POST, GET | `/api/v1/projects` |
| GET, PATCH, DELETE | `/api/v1/projects/{project_id}` |
| GET, PUT | `/api/v1/projects/{project_id}/artifacts/{kind}` |
| POST, GET | `/api/v1/projects/{project_id}/tasks` |
| PATCH, DELETE | `/api/v1/projects/{project_id}/tasks/{task_id}` |
| POST | `/api/v1/projects/{project_id}/backlog/from-story-map` |
| POST, GET | `/api/v1/projects/{project_id}/sprints` |
| PUT | `/api/v1/projects/{project_id}/sprints/{sprint_id}` |
| PATCH | `/api/v1/projects/{project_id}/sprints/{sprint_id}/status` |
| POST, GET | `/api/v1/projects/{project_id}/ceremonies/{kind}` |
| PUT | `/api/v1/projects/{project_id}/ceremonies/{kind}/{ceremony_id}` |
| GET | `/api/v1/projects/{project_id}/progress` |
| POST, GET | `/api/v1/projects/{project_id}/coach` |

Вне OpenAPI дополнительно доступны `/docs`, `/docs/oauth2-redirect`, смонтированные `/static/swagger/*`. В аудитном HTTP-процессе проверены `/docs`, JS/CSS, health, schemas, проекты, задачи, материалы, прогресс и отключённый coach; спринты/встречи проверены существующими интеграционными тестами, не отдельным live HTTP-проходом. [OpenAPI снимок](/private/tmp/hakai-audit-evidence/openapi.json).

## 7. Результаты запуска приложения

Uvicorn работал только на `127.0.0.1:18765`, с БД `/private/tmp/hakai-audit-evidence/http.sqlite3`, пустыми ключами и выключенной квотой. Загрузка `.env` отключена до импорта backend. В sandbox bind был запрещён (`Errno 1 operation not permitted`); изолированная повторная проверка с разрешением локального сервера успешно выполнена. Сервер после аудита остановлен.

| Проверка | HTTP |
|---|---|
| health | 200 |
| openapi | 200 |
| docs/schema availability | 200 |
| docs/schema availability | 200 |
| docs/schema availability | 200 |
| docs/schema availability | 200 |
| anonymous create | 201 |
| independent anonymous client reads project | 200 |
| create task | 201 |
| direct todo to done without evidence | 200 |
| stale client first edit | 200 |
| stale client second edit without version | 200 |
| deterministic progress | 200 |
| artifact save | 200 |
| artifact stale write rejected | 409 |
| AI disabled | 503 |
| manual edit after AI error | 200 |
| idempotency first POST | 201 |
| idempotency repeated POST | 201 |
| data persists after restart | 200 |
| independent anonymous deletion | 204 |

Особенно значимые наблюдения:

1. Два независимых анонимных клиента: B читает созданный A проект и удаляет его. Это воспроизведение отсутствия контроля доступа, а не обход существующей схемы auth.
2. Критическая задача с acceptance criterion закрывается напрямую из todo, без материала/проверяющего. Затем `/progress` возвращает `100%` при отсутствии утверждённого плана и требований. Расчёт арифметически детерминирован, но не выражает готовность по §17 ТЗ.
3. Два последовательных PATCH одной задачи принимаются без версии; второй записывает устаревшую правку. Сетевой race не требовался для воспроизведения lost update; конкурентные тесты материалов отдельно существуют.
4. Материал с ожидаемой версией 0 сохраняется один раз, второй PUT с 0 получает `409 version_conflict`.
5. Два POST задач с одинаковым `Idempotency-Key` дают `201` и **разные UUID**. Идемпотентность преобразования story-map→backlog существует отдельно и не заменяет общий протокол.
6. После остановки и повторного запуска Uvicorn все три синтетические задачи остаются в БД. Проверки SQLite прошли.

Полный журнал синтетических HTTP-ответов: [http-checks.json](/private/tmp/hakai-audit-evidence/http-checks.json). Harness: [hakai-audit-http.py](/private/tmp/hakai-audit-http.py); запуск из корня изолированного клона: `env -i PATH=/usr/bin:/bin /private/tmp/hakai-audit-venv/bin/python /private/tmp/hakai-audit-http.py`. Повтор использует ту же временную БД и создаёт новые синтетические UUID.

### Проверка устаревшего контекста ИИ

Отдельный TestClient с подставным провайдером изменил описание проекта **между чтением контекста и возвратом ответа**. `POST /coach` вернул `200`, `base_version=0`, признака stale нет. Последующий PUT предложенного материала с этой версией также дал `200`. Провайдер не обращался к сети. Текущая защита сравнивает только версию конкретного материала; она не отслеживает изменение проекта, состава, задач или других исходных данных. [CoachService.advise][coach], [ProjectService.save_artifact][projects], [context-check.json](/private/tmp/hakai-audit-evidence/context-check.json), [проверочный скрипт](/private/tmp/hakai-audit-context-check.py).

## 8. Результаты тестов и линтеров

### Существующие backend-тесты

**84 passed, 1 warning in 1.11s**, exit 0. Запуск существующего набора pytest 8.3.5 без изменения тестов. Обёртка отключает dotenv и TCP, задаёт тестовые переменные окружения, вызывает `pytest -q -p no:cacheprovider --junitxml=...` в изолированном клоне. [Обёртка](/private/tmp/hakai-audit-run-tests.py), [полный вывод](/private/tmp/hakai-audit-evidence/pytest.txt), [JUnit](/private/tmp/hakai-audit-evidence/pytest.xml).

```sh
cd /private/tmp/hakai-audit-20261210
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin PYTHONPATH=/private/tmp/hakai-audit-20261210 PYTHONDONTWRITEBYTECODE=1 /private/tmp/hakai-audit-venv/bin/python /private/tmp/hakai-audit-run-tests.py
```

Покрытие сценариями, без заявления о проценте code coverage:

- Ручной цикл, повторный запуск, схемы/даты, story-map→backlog, спринты и Daily/Demo/Retro: [test_workflows.py][testwork].
- Версии материалов, конкурентная запись, атомарность, невозможность смешать задачи разных проектов: [test_workflows.py][testwork], [test_review.py][testreview]. Это не проверка пользовательской авторизации.
- Миграция v1→v2, rollback DDL, переоткрытие задач и снимки закрытого спринта: [test_project_integrity.py][testproject].
- Отсутствие автоматической записи советов в материалы, отказ от выдуманных research evidence, ошибки провайдера: [test_coach.py][testcoach], [test_ai_integrity.py][testai].
- GigaChat: 12 режимов, quota gate, отсутствие ключей, JSON wrappers, schema/text fallback, finish_reason, safe errors: [test_gigachat.py][testgiga]. Реальная модель не вызывалась.
- API-целостность, health, OpenAPI и локальный Swagger: [test_api_integrity.py][testapi].

Предупреждение: Starlette TestClient обращается к deprecated `anyio.abc.BlockingPortal`; рекомендованное в тексте warning имя — `anyio.from_thread.BlockingPortal`. Это предупреждение зависимости; тесты не падают. Не исправлялось.

Набора приёмки Anti-Slop §38.10, проверки приватных пользователей, DAG, честных подтверждений критических результатов и реальной модели ещё нет. `docs/TESTING.md` отсутствует. Старое утверждение о 48 тестах в [BACKEND.md][handoff] — историческая запись, не результат этого аудита.

### Ruff check

`/private/tmp/hakai-audit-venv/bin/ruff check backend tests --output-format concise`: **exit 1, 58 ошибок** (E501, I001, UP035, UP006), файлы `backend/ai/{client,coach,prompts,provider,schemas}.py` и `tests/test_gigachat.py`. Автоисправление не выполнялось. [Полный вывод](/private/tmp/hakai-audit-evidence/ruff-check.txt).

### Ruff format

`/private/tmp/hakai-audit-venv/bin/ruff format --check backend tests`: **exit 1**, 6 файлов требуют форматирования, 20 уже соответствуют: `ai/__init__.py`, `ai/client.py`, `ai/coach.py`, `ai/provider.py`, `ai/schemas.py`, `tests/test_gigachat.py`. [Полный вывод](/private/tmp/hakai-audit-evidence/ruff-format.txt).

### Зависимости и границы проверок

`pip check`: exit 0, broken requirements не обнаружены. Системный Python не менялся. Frontend typecheck/build и браузерные тесты не запускались: область — backend-аудит; интеграция frontend проверена чтением реального service layer. Ни результаты старой сборки, ни описания README не выданы за свежую проверку.

## 9. Матрица соответствия ТЗ 2.1.1

Статус относится к направлению **в целом**: IMPLEMENTED — подтверждено полностью в указанном объёме; PARTIAL — есть полезная часть; MISSING — нет сущностей/операций в проверенном коде; CONFLICT — существующее поведение противоречит ТЗ; UNVERIFIED — фактических проверок недостаточно. Отсутствие IMPLEMENTED для крупных направлений не означает отсутствия работающих компонентов.

| Направление | Статус | Основание и расхождение |
|---|---|---|
| Авторизация и безопасность (§3,34) | CONFLICT | Все маршруты анонимны, securitySchemes нет; чтение/удаление другим клиентом 200/204. [routes][routes], §7. Валидация и safe errors есть. |
| Многопользовательская архитектура (§3,9,31) | PARTIAL | project_id, транзакции, проверки связей; нет user identity/membership. [store][store], [require][projects]. |
| Проекты, участники и приглашения (§9) | PARTIAL | CRUD проектов и team по именам; нет event deadline/timezone, приглашений, отзыва, сроков и перехода владения. [ProjectCreate][models], [ProjectService][projects]. |
| Системные и рабочие роли (§2,12) | CONFLICT | Только свободный TeamMember.role, системных ролей/прав нет; нет отдельного подтверждения назначения. [models][models], [routes][routes]. |
| Командное лобби (§9) | MISSING | Нет lobby/readiness/startup сущностей и endpoint; полный состав §5–6. |
| Анкеты навыков (§10) | MISSING | Нет навыков, самооценки, предпочтений и доступности в TeamMember. [models][models]. |
| Загрузка и анализ кейсов (§11) | MISSING | Нет case/file/text extraction API и моделей источника; старый research_plan не анализ кейса. §5–6, [models][models]. |
| Версионирование требований (§11,22) | MISSING | Нет Requirement/CaseVersion/source quote; версия artifacts относится к иному документу. [DDL][store], [ArtifactKind][models]. |
| Концепции и паспорт (§13) | PARTIAL | Idea/Canvas хранят проблему, решение, риски; нет утверждения, связей с требованиями и истории паспорта. [models][models], [save_artifact][store]. |
| Формирование и утверждение плана (§14) | PARTIAL | SprintCreate валидирует даты/task_ids, сервис — принадлежность и занятость задачи; нет полного плана, role approval, ресурсов и атомарного approve. [SprintCreate][models], [_validate_sprint_tasks][projects]. |
| PDLC и контрольные точки (§7–8) | MISSING | Спринты не являются командными checkpoints PDLC; глав/критериев перехода нет. §5–6. |
| Задачи и допустимые переходы (§15) | CONFLICT | CRUD работает, но только 4 статуса и любой переход; todo→done без evidence воспроизведён. [TaskStatus][models], [update_task][projects], §7. |
| DAG зависимостей (§14–15) | MISSING | Нет dependency edges, проверки циклов и блокировок. [TaskCreate][models], [DDL][store]. |
| Критический путь и загрузка (§14.3) | MISSING | Нет effort/dependencies/availability, алгоритмов расчёта расписания. [models][models], [projects][projects]. |
| Артефакты и подтверждение результатов (§15.5–6) | PARTIAL | Есть материалы этапов и acceptance_criteria, но нет task results, reviewers, verification records и аннулирования подтверждений. [models][models], §7. |
| Детерминированный прогресс (§17) | PARTIAL | task_statistics детерминирован, нулевой знаменатель None; считает все tasks, нет 4 показателей/утверждённого плана. [task_statistics/progress][projects], §7. |
| Серверное состояние мира (§8,16) | MISSING | Нет persisted world/character positions/routes/checkpoints. §5–6. |
| Контекстная архитектура Hako (§18) | PARTIAL | Согласованный snapshot проекта, материалов, задач, спринтов, встреч; передаётся целиком без task/user scope, нет кейса/требований/приватности. [context][projects], [CoachService][coach]. |
| Интеграция GigaChat (§28,32) | PARTIAL | Активный provider, GIGACHAT_MODEL, TLS, timeout/errors, offline tests. Квота, актуальная модель и реальные ответы UNVERIFIED. [client][client], [provider][provider], [tests][testgiga]. |
| Anti-Slop и серверная валидация (§18.7,32.6) | PARTIAL | Schema checks, запрет AI evidence и прямой записи материалов; нет цитат, requirement coverage, graph/resource checks, feedback, selection critique/provenance. [CoachService][coach], [models][models], [tests][testcoach]. |
| Фоновые ИИ-задания (§32.3) | MISSING | HTTP ожидает генерацию; async не persistent job. Нет job table/lease/recovery/cancel API. [routes][routes], [coach][coach], [DDL][store]. |
| Идемпотентность и конкурентные изменения (§14,31) | PARTIAL | Artifact expected_version и story dedup есть; задачи/проекты/спринты без CAS, ключ POST игнорируется. [projects][projects], §7–8. |
| Защита от устаревших результатов (§32.2) | PARTIAL | base_version одного материала, нет полной версии контекста и stale state. Изменение проекта во время ответа не блокирует применение. [coach][coach], §7. |
| Защита от prompt injection (§32.4) | PARTIAL | Недоверенный контекст помечен в активном system prompt, прямой записи/выполнения команд нет. Нет case pipeline/ACL и adversarial acceptance набора. [provider][provider], [coach][coach]. Эффективность модели UNVERIFIED. |
| Проактивность и мониторинг дедлайнов (§19) | MISSING | Blockers агрегируются из Daily по запросу; нет расписания, task deadlines и автономного мониторинга. [progress][projects], [DDL][store]. |
| Уведомления (§21) | MISSING | Нет notification model/store/API/dedup/recipient scope. §5–6. |
| Перепланирование (§20) | PARTIAL | Правка planned sprint и возврат unfinished tasks; нет proposal diff/approval, requirement coverage и защиты выполненной части нового маршрута. [update_sprint/transition_sprint][projects]. |
| Приватность личных чатов (§18.3) | MISSING | Личных диалогов нет; общая coach history без автора/visibility доступна анонимно. [CoachReply][models], [history][coach], [routes][routes]. |
| Многопользовательская синхронизация (§31) | MISSING | Нет событий, polling/cursor, WS/SSE; frontend загружает snapshot на mount. [service.ts][frontend], [main.tsx][frontmain]. |
| Ментор (§23,37 P0) | MISSING | Нет mentor membership/comment/help-request API. UI-наставник — ИИ, не кабинет человека. §5–6. |
| Чек-лист защиты (§25,37) | MISSING | Demo хранит свободные списки, нет checklist criteria/submission/versioned evidence. [Demo][models], §5–6. |
| История решений (§24) | PARTIAL | Есть coach history и снимок sprint.result, но нет actor/reason/event audit; upsert материалов не хранит прошлый JSON. [store][store], [coach][coach]. |
| Тестирование (§38) | PARTIAL | 84 успешных старых сценария и offline GigaChat; новые критические инварианты не покрыты, Ruff падает. §8. |

## 10. Проблемы безопасности

| Приоритет | Находка | Следствие и проверка |
|---|---|---|
| P0, блокирует общий сервер | Отсутствуют identity и project authorization | Любой достигший API клиент может читать, изменять и удалять проекты; §7, [routes][routes]. CORS не заменяет проверку доступа. |
| P0 | Нет приватной области сообщений/автора | История coach общая и без ограничения пользователя; персональные данные нельзя считать защищёнными. [CoachReply][models], [history][coach]. |
| P0 | Нет полномочий подтверждающего | Статус done и материалы меняются любым клиентом; сервер не устанавливает, кто подтвердил результат. [update_task/save_artifact][projects]. |
| P0 | Lost updates, неполная защита AI context | Устаревший клиент и предложение могут перезаписать актуальные решения; §7. |
| P0 до включения публичного AI | Нет пользовательских квот/rate limits | Доступный клиент может многократно вызывать coach при включённом провайдере. Quota-confirmation boolean — разрешение включения, не механизм лимита. [routes][routes], [provider][provider]. |

Полезные существующие защиты: Pydantic extra=forbid и ограничения строк/списков, параметризованные SQL values, проверка принадлежности сущностей проекту, FK и rollback, безопасные HTTP-ошибки, TLS verify в GigaChat, запрет paid fallback OpenRouter и закрытый quota gate GigaChat. Это не компенсирует отсутствие ACL. [models][models], [store][store], [main.py][main], [provider][provider], [client.py][client].

Не заявляется, что prompt injection решён одной инструкцией. Активная цепочка не предоставляет модели инструмента выполнения команд/SQL, но семантическое содержание советов не проверено adversarial модельными тестами. Секреты из конфигураций не раскрывались; полного аудита всей Git-истории на секреты не проводили.

## 11. Технический долг

1. **Документы старого продукта.** README говорит об отсутствии frontend и OpenRouter, хотя main содержит frontend и выбирает GigaChat; MVP относит auth к P2, ТЗ — к P0. Нет docs/SPECIFICATION.md 2.1.1, API_CONTRACT.md, DECISIONS.md, AI_BEHAVIOR.md, TESTING.md и coordination/* новой схемы. Существующий контракт — docs/API.md, архитектура — корневой ARCHITECTURE.md. [README][readme], [MVP][mvp], [BACKEND][handoff], [API][api].
2. **Идентичность через имена.** Переименование/выход нельзя безопасно отделить от назначения задач; обновление команды валидирует текущие assignees вместо сохранения истории membership. [update_project][projects], [TeamMember][models].
3. **JSON persistence.** Хороша для существующих материалов, но новые связи пользователей/графа/требований требуют явных FK/индексов. Не переносить все новые сущности в непрозрачный JSON автоматически. [DDL][store].
4. **Нет object revisions и полного audit trail.** updated_at не обеспечивает CAS; version материала не сохраняет редакции. [models][models], [save_artifact][store].
5. **Две AI-поверхности.** Существуют активный provider и отдельный AICoachService с другими DTO; возможны несовместимые инструкции. Не удалять до согласования AI-контракта. [provider][provider], [aicoach][aicoach].
6. **Конфигурация разнесена.** Settings и GigaChatClient читают env отдельно; `load_dotenv` вызывается на импорте AI client. Тесты требуют явной изоляции окружения. [config][config], [client][client].
7. **Контекст разрастается.** `context()` собирает все tasks/sprints/ceremonies; provider ограничивает 80 000 символов, но нет отбора по операции, токен-бюджета и ограничений истории. [context][projects], [provider][provider].
8. **SDK lifecycle/usage.** На каждый GigaChat-запрос создаётся SDK client; token auth и retry делегируются SDK, политика/метрики на уровне приложения не настроены, usage не сохраняется. Проверка исходников установленного SDK подтвердила auth/token/retry механизмы, но их реальное поведение с провайдером не тестировалось. [client][client].
9. **Fallback скрывает часть структуры.** Некорректный CoachAdvice может стать text-only summary с отброшенным draft и пустыми списками warnings/questions. Это не применение плохого draft, но пользователю не передаётся явный validation-status/provenance. Нужен контракт честных состояний, а не обязательный отказ от полезного текста. [generate_structured/_coach_text_fallback][client], [tests][testgiga].
10. **Интеграция UI ограничена.** Реальный service.ts сохраняет проект, idea/canvas, историю и обращения к coach; изменения остальных рабочих разделов явно отклоняет. Нет фоновой синхронизации. Полный Kanban/API UI-сценарий не реализован подключением существующих endpoint автоматически. [service.ts][frontend].
11. **Качество/эксплуатация.** Ruff не проходит; нет найденного CI workflow, транзитивного Python lock, job recovery, production backup/deploy и load test evidence. Успешный локальный startup не даёт гарантии эксплуатационной готовности (§8).

## 12. Компоненты, которые следует сохранить

| Компонент | Решение |
|---|---|
| create_app/lifespan/injection | Сохранить подход, внедрять новые зависимости здесь; branding и auth wiring потребуют планового изменения. [main][main] |
| Repository/Database.transaction | Сохранить границу и атомарность; использовать существующий механизм миграций до выявления конкретной необходимости нового инструмента. [store][store] |
| Pydantic strict field set и errors envelope | Сохранить базовые модели/формат `error.code/message`; расширить новые домены согласованно. [models][models], [main][main] |
| Материалы + expected_version | Сохранить механизм CAS и старые данные; добавить историю и draft/approval, не выдавая Canvas за весь паспорт. [save_artifact][projects] |
| Story-map→backlog и sprint integrity | Сохранить проверенные функции как legacy workflow/средства ручной работы; связь с новым планом определить отдельно. [projects][projects], [testwork][testwork] |
| CoachProvider и отдельное хранение советов | Сохранить архитектурную границу и запрет прямых изменений; расширить scope/versions/provenance. [provider][provider], [coach][coach] |
| GigaChat SDK wrapper | Сохранить TLS, timeout и safe errors; доработать lifecycle, budget, retry/usage policy и тестирование. [client][client] |
| Тесты, Swagger assets | Сохранить успешные regression tests, local Swagger и license; использовать как baseline. [testreview][testreview], [main][main] |

Понятие «сохранить без изменений» применимо к проверенным вспомогательным механизмам и тестам в их текущем объёме. Большинство продуктовых сервисов потребует расширения по новому ТЗ; объявлять весь текущий модуль полностью готовым было бы неверно.

## 13. Предлагаемые архитектурные изменения

Это предложение по результатам аудита, **не принятое решение и не реализация**. Сохранять модульный монолит, Python/FastAPI/Pydantic/SQLite и существующие каталоги. Выделять новые модули внутри api/services/database/ai по мере появления сценариев; не создавать отдельную инфраструктуру ради названий модулей.

1. **Identity/access.** User, session, ProjectMembership, scoped invitation; серверный current_user и централизованная проверка active membership/permission для каждого проектного действия. Системную роль отделить от рабочих навыков/ролей. Владение и передача прав — транзакционно; legacy проекты требуют явной процедуры назначения владельца, не автоматической выдачи первому посетителю.
2. **Версии и история.** Обязательные object revisions для общих mutable объектов; audit actor/reason; операции compare-and-swap и единый 409 envelope. История документов отдельно от текущего snapshot. Идемпотентность значимых POST хранить по actor/project/operation/key и fingerprint запроса; тот же ключ с другим payload отклонять.
3. **Запуск проекта.** Event timing/timezone, membership/readiness, skills/availability, CaseVersion + extracted text + source ranges, RequirementVersion/approval, Concept/Passport, RoleProposal, PlanDraft/ApprovedPlan. Ручной ввод сохраняет доступность без ИИ. Загрузка ограничивает формат/размер; extraction failure явно возвращает ручной путь.
4. **Рабочее ядро.** Плоские tasks + step checklists; TaskDependency, verification policy, result versions, criterion confirmations, PDLC checkpoints. Один сервис переходов валидирует ACL, причины и evidence; изменения результата инвалидируют связанные подтверждения. DAG/ресурсы/критический путь вычисляются программно.
5. **Проекции.** ProgressService рассчитывает четыре отдельные метрики §17; WorldState строится из тех же подтверждённых задач/checkpoints, не из свободного ответа модели. Хранить версию snapshot и необходимые устойчивые состояния мира, не доверять координатам/готовности от клиента.
6. **Hako.** Один действующий GigaChat adapter за CoachProvider, конфигурация модели через GIGACHAT_MODEL. ContextBuilder получает actor/scope/operation и фиксирует версии источников. Значимые предложения отдельно от рабочих данных: draft → validated → approved/rejected/stale; apply повторно проверяет права/версии/структуру в транзакции. Не смешивать server validation и истинность текста. Допускается максимум одна автоматическая repair-попытка P0; выборочная критика — в пределах бюджета.
7. **Фоновые задания.** Сначала оценить простой persistent job table в SQLite и ограниченный worker с lease, bounded retries/backoff/recovery, cancellation и context revision. Не удерживать write transaction при вызове модели. Отдельный брокер не обоснован текущими данными, окончательный способ запуска worker согласовать с деплоем.
8. **События и мониторинг.** Audit/event record сохранять в одной транзакции с изменением; из него строить snapshots/notifications. Для P0 рассмотреть короткий polling по revision/cursor как самый простой исходный вариант. Если latency/нагрузка требуют, выбрать SSE после измерений. События фильтровать по правам; reconnect возвращает актуальный snapshot. Server scheduler обрабатывает дедлайны и dedup уведомлений независимо от открытого браузера.
9. **Приватность и завершение.** Private conversation owner/scope и явное share, mentor membership/comments/help requests, checklist criteria и ручная фиксация сдачи уполномоченным пользователем.

SQLite не заменяется автоматически. ORM, auth mechanism, migration framework, транспорт и worker runtime требуют согласования в §16. Новые зависимости в этом аудите не добавлены. Основание предложения — пробелы §9 и существующие границы §4–5; переход на PostgreSQL имеет смысл обсуждать после измерений, а не как условие старта.

## 14. Приоритетный план реализации P0

Каждый шаг — небольшой PR с тестами и обновлением согласованных контрактов. Порядок учитывает зависимости нового ТЗ; сроков команды в доступных данных нет, поэтому оценки календарной длительности не выдумываются.

| Порядок | Результат | Критерий готовности |
|---|---|---|
| 0 | Согласованные auth/legacy ownership/API решения и актуальные docs | ADR и v2.1.1 доступны backend/frontend/AI; текущее API не переименовано молча |
| 1 | Identity, sessions, memberships, invitations, scoped access | A/B не читают чужие проекты/coach; revoked/expired invite не работает; роль не повышается клиентом; logout отзывает сессию |
| 2 | Object revisions, audit и idempotency | Два изменения одной версии дают success+409; повтор утверждения возвращает прежний результат; actor/reason записаны |
| 3 | Project timing, lobby, skills и ручные case/requirements | Полный ручной запуск без модели, UTC/timezone, подтверждение состава и требований, неизменяемые версии |
| 4 | Persistent AI jobs + context/proposals и анализ кейса | Job переживает restart; cancel/stale result не применяются; цитаты существуют; роли/концепция подтверждаются пользователем |
| 5 | ApprovedPlan, task DAG/ресурсы, task verification | Cycle/foreign ID/bad dates отвергаются; effort/availability проверены; approve атомарен; критическое done требует evidence |
| 6 | Checkpoints, 4 progress metrics, WorldState и Kanban API | Map и Kanban отражают один статус; reopening инвалидирует зависимые подтверждения; нулевые метрики undefined |
| 7 | Events/synchronization, deadlines/notifications, basic replanning | Второй клиент обновляется; reconnect не повторяет старые события; закрытый сайт не останавливает дедлайны |
| 8 | Private chats, минимальный mentor, checklist/submission | Нет утечки в общую сводку; mentor видит разрешённый проект; комментарии и сдача имеют автора/основание |
| 9 | Сквозная приёмка и демонстрация | Anti-Slop §38.10, offline failures, concurrency/privacy/restart; Ruff и интеграционные проверки проходят |

Anti-Slop, ACL, manual fallback и тесты внедряются вместе с каждым сценарием, не откладываются целиком на последний шаг. Часть backend/frontend/AI работ можно вести параллельно после фиксации DTO, но общей синхронизации агентов/разработчиков без обмена контрактами не предполагается.

## 15. Зависимости от других разработчиков

| Направление | Что передать/получить |
|---|---|
| Тимлид | Утверждение новой очередности P0, срока демонстрации, auth/ownership ADR, процедуры переноса старых проектов и общего API; передача через документы/PR |
| Frontend | Новый session flow, 401/403/409, stable membership ids вместо имени, версии операций, job/proposal states, снимок мира, cursor/reconnect; сейчас HTTP-адаптер ограничен idea/canvas [service.ts][frontend] |
| AI-разработчик | Один активный adapter, доступная модель/квота без публикации ключа, версии инструкций/схем, DTO источников/предложений, failure/repair budget, usage и fixed evaluation cases |
| Разработчик бизнес-логики | Разделить владельцев task transitions/DAG/checkpoints/progress/plan validation; избежать параллельной реализации одного расчёта в projects.py и AI |
| Дизайн | Состояния blocked/review/stale/error/undefined, feedback и источники, отсутствие фиктивного процента готовности; frontend не вычисляет фактическую готовность |
| QA/аналитика | Фиксированные входы §38.10, два пользователя, перезапуск, отмена job, stale apply, приватность, реальные доказательства; результаты модели отдельно от server invariants |

Сообщения участникам не отправлены: пользователь запросил локальный аудит, а не внешнюю рассылку.

## 16. Вопросы, требующие согласования

1. Какой auth/session flow поддержит первый деплой: origin frontend/backend, HTTPS, account identifier и подтверждённый канал? Не выбирать JWT или cookies только по привычке; зафиксировать session revocation, срок действия, CSRF/CORS требования выбранного варианта. Recovery без настроенного канала честно обозначить как ограничение (§3 ТЗ).
2. Кто является владельцем каждого существующего проекта без user identity? Нужна проверяемая административная миграция; не назначать доступ по произвольному заявлению клиента.
3. Сохраняем ли `/api/v1` для старого UI и расширяем контракт либо выпускаем согласованный новый namespace? `team`/`assignee`, новые статусы, expected_version, обязательные поля и ограничения операций потенциально breaking.
4. Какие модули бизнес-логики закреплены за каждым backend-разработчиком и какие AI DTO уже готовятся? Фактических актуальных coordination docs нет.
5. Где будет исполняться persistent worker/scheduler и сколько процессов допускается с SQLite? На основании этого подтвердить lease/recovery и транспорт sync.
6. Что считать простым self-verified заданием, какие critical checkpoints требуют другого проверяющего, и как фиксировать исключение для одного участника?
7. Какая доступная по ключу модель GigaChat и лимиты разрешены для smoke/evaluation? GigaChat 4 не блокирует запуск. Для проверки модели понадобится отдельное разрешение на реальный API-вызов; в рамках этого аудита его не было.
8. Каков срок демонстрации и согласованный минимальный end-to-end срез внутри P0? Не исключать auth, Anti-Slop, сохранение, права и приватность ради анимаций.
9. Нужен ли ORM/migration framework уже на ближайшем шаге? Сейчас sqlite3 работает; сначала оценить конкретную миграцию и сложность связей. Окончательный выбор не сделан.

Изменения контрактов, которые нельзя делать молча: `assignee: name → membership_id`, team DTO, status enum и transition commands, обязательные revisions, scope чатов, async coach jobs, формат progress и мира, plan approval, auth middleware. [Текущие DTO][models], [API.md][api], [frontend mapping][frontend].

## 17. Первая конкретная задача разработки после аудита

**Цель:** закрыть анонимный доступ к проектам и создать основу пользовательских прав, сохранив текущие ручные сценарии и данные.

**Контекст:** маршруты сейчас доступны без identity; воспроизведены read/delete другим клиентом (§7). Без membership нельзя безопасно создавать личные чаты, invitations и approvals.

**Первое действие:** подготовить на согласование короткий ADR и API-дополнение для identity/session/ProjectMembership и миграции владельцев legacy проектов. После выбора механизма реализовать один вертикальный срез: регистрация/вход/выход → создание принадлежащего пользователю проекта → разрешённый список/чтение/изменение/удаление → отказ постороннему. Это задача после аудита; код сейчас не пишется.

**Необходимые файлы:** backend/main.py, config.py, api/models.py, api/routes.py, services/projects.py, services/coach.py, database/store.py, tests/conftest.py, docs/API.md; новые auth/access файлы — внутри согласованных текущих каталогов. [Исходные API][routes], [модель][models], [DDL][store].

**Разрешённая область будущей работы:** backend identity/access, минимальная миграция и её тесты, API/ADR документация. Frontend и AI-модули не редактировать без согласованного совместного шага. Сначала отдельная ветка `codex/...`, не main.

**Ограничения:** механизм сессии выбрать после ADR; не раздавать legacy ownership автоматически; не терять старые материалы/спринты; рабочие роли не дают системных прав; ключи остаются на сервере; provider не вызывается в auth-тестах. Не смешивать эту задачу с реализацией всего нового ядра.

**Критерии готовности:**

- У request есть проверенная identity; список проектов ограничен активными memberships.
- Чужие project/task/artifact/sprint/ceremony/progress/coach endpoints закрыты проверкой сервера; отсутствие/недостаток прав имеет согласованный безопасный ответ.
- Новый проект получает владельца атомарно; повышать роль через произвольный payload нельзя.
- Logout делает сессию недействительной; пароли/токены не возвращаются в project DTO и не попадают в логи.
- Миграция legacy данных имеет явную процедуру владельца и rollback на ошибке.
- Старые ручные workflows продолжают работать через авторизованный fixture.

**Необходимые тесты:** A/B isolation на каждом типе маршрутов, anonymous denial, role escalation, session expiry/logout, atomic project ownership, migration/restart/rollback, regression текущих 84 сценариев после адаптации fixture; все Ruff checks. Конкретный парольный/session safety набор уточняется после выбора auth design.

**Зависимости:** тимлид утверждает ownership/auth ADR, frontend — session flow и ошибки; AI-разработчик подтверждает, что context builder получает identity/scope. Проверяемый результат — небольшой PR с этим срезом, а не обещание полного P0.

## Приложение: доказательства и сохранность

Все проверочные скрипты, JSON/OpenAPI, логи и venv созданы в `/private/tmp`, не в исходниках приложения. Эти временные пути могут быть очищены ОС; существенные результаты включены непосредственно в отчёт. Для воспроизведения позже нужен тот же commit и установка requirements-dev в Python 3.12.

После проверок `git diff --exit-code origin/main -- backend tests frontend docs AGENTS.md README.md ARCHITECTURE.md pyproject.toml` в изолированном клоне пуст; `git status --porcelain` пуст. В исходной папке чата единственное разрешённое добавление — `docs/BACKEND_AUDIT.md`. Соседняя копия не менялась. Синтетическая HTTP-БД очищена через тестовый DELETE проекта; пользовательские БД не открывались. Никаких коммитов/push или изменений удалённого репозитория.

### Ссылки на код проверенного коммита

Ниже — permalink на точный проверенный commit. Упомянутые в тексте имена классов/функций позволяют найти реализацию независимо от будущих изменений main.

[main]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/main.py#L28
[projects]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/services/projects.py#L36
[store]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/database/store.py#L13
[models]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/api/models.py#L30
[routes]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/api/routes.py#L31
[coach]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/services/coach.py#L33
[provider]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/ai/provider.py#L160
[client]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/ai/client.py#L31
[config]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/config.py#L16
[aicoach]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/ai/coach.py#L27
[aischemas]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/ai/schemas.py#L9
[readme]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/README.md
[handoff]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/docs/BACKEND.md
[mvp]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/docs/MVP.md#L435
[api]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/docs/API.md
[agents]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/AGENTS.md
[req]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/requirements.txt
[devreq]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/backend/requirements-dev.txt
[pyproject]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/pyproject.toml
[package]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/frontend/package.json
[frontend]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/frontend/src/service.ts#L36
[frontmain]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/frontend/src/main.tsx#L45
[testwork]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_workflows.py
[testreview]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_review.py
[testproject]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_project_integrity.py
[testcoach]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_coach.py
[testai]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_ai_integrity.py
[testgiga]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_gigachat.py
[testapi]: https://github.com/galicaninmihail1-create/unc5-hackathon-2026/blob/ea1508b9d55df31b12b70f02a19d5f56ad179468/tests/test_api_integrity.py
