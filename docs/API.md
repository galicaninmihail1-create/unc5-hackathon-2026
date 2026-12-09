# Backend API v1

Контракт версии `/api/v1` включает авторизацию BE-001. Форматы существующих
проектных ресурсов сохранены. Новые требования к сессии и правам обязательны
для всех проектных маршрутов.

Базовый адрес: `http://localhost:8000/api/v1`. Обмен — JSON UTF-8.
Даты — `YYYY-MM-DD`; серверные временные метки — ISO 8601 UTC.
Идентификаторы сущностей создаёт сервер (UUID).

Полная машинная спецификация: `/openapi.json`; интерактивная: `/docs`.
Точные схемы содержимого динамических полей `data`: `GET /api/v1/schemas`.
Модели — `backend/api/models.py`. Неизвестные поля запрещены.
Строки очищаются от пробелов по краям; названия непустые, до 200 символов;
тексты — до 10 000. Большинство строковых списков ограничено 100 элементами.

## Системные маршруты

| Метод | Путь | Результат |
|---|---|---|
| GET | `/health` | `200 {"status":"ok"}`, если доступна таблица проектов. При ошибке чтения возвращает 503 |
| GET | `/schemas` | `200 {artifacts: {...JSON Schema}, ceremonies: {...JSON Schema}}` |

## Авторизация

Пути ниже относительны к `/api/v1`.

| Метод | Путь | JSON запроса | Успех |
|---|---|---|---|
| POST | `/auth/register` | `username`, `display_name`, `password` | `201 User` и cookie |
| POST | `/auth/login` | `username`, `password` | `200 User` и новая cookie |
| POST | `/auth/logout` | Без тела | `204`, отзыв переданной сессии и очистка cookie |
| GET | `/auth/me` | Без тела | `200 User` текущей сессии |

`User` содержит только `id`, `username`, `display_name`. Имя входа содержит 3–32
латинские буквы, цифры или подчёркивания, регистр не учитывается. Пароль при
регистрации длиной 15–128 символов сохраняет пробелы. Восстановление пароля
зависит от канала доставки и выходит за рамки BE-001.

Перед загрузкой workspace вызвать `GET /auth/me`. При `401` показать вход.
Браузер принимает cookie из `Set-Cookie` и отправляет её сам. При относительных
запросах через уже существующий Vite proxy достаточно `credentials: 'same-origin'`
(значение fetch по умолчанию). Для отдельного **same-site** origin использовать
`credentials: 'include'` и добавить точный origin frontend в `CORS_ORIGINS`.
Для каждого POST, PUT, PATCH и DELETE, включая вход и выход, установить
`X-Hakai-CSRF: 1`. При JSON добавить `Content-Type: application/json`.
Браузер формирует `Origin` автоматически. Разные сайты при `SameSite=Lax`
требуют согласованного изменения схемы размещения. Предпочтителен единый HTTPS origin.

```ts
await fetch('/api/v1/auth/login', {
  method: 'POST',
  credentials: 'same-origin',
  headers: { 'Content-Type': 'application/json', 'X-Hakai-CSRF': '1' },
  body: JSON.stringify({ username, password }),
})
```

| Статус | Обработка |
|---|---|
| 401 `authentication_required` | Перейти к входу. |
| 401 `invalid_credentials` | Показать ошибку входа. |
| 403 `csrf_rejected` | Проверить заголовок и origin. |
| 403 `forbidden` | Сообщить о нехватке прав. |
| 404 `not_found` | Проект или вложенный ресурс недоступен либо отсутствует. |
| 409 `username_taken` | Предложить выбрать другое имя или войти. |
| 429 `auth_rate_limited` | Прочитать `Retry-After` в секундах перед повтором. |

Публичны health, schemas и документация. Список проектов фильтруется на сервере.
Создатель проекта получает системную роль тимлида. Поля `team[].role` и
`assignee` остаются прежними рабочими данными.

| Системная роль | Доступ при состоянии `active` |
|---|---|
| `teamlead` | Данные проекта, мутации, Hako, управление приглашениями и составом |
| `member` | Чтение проекта и активного состава, общая история Hako, собственный выход |
| `mentor` | Чтение рабочих данных и активного состава, собственный выход |

Только тимлид видит заявки и бывших участников. Состояния `pending`, `left`
и `removed` не дают доступа к рабочему пространству. Выйти или отозвать свою
заявку можно с действующей сессией. Тимлид может выйти после передачи полномочий
активному участнику с ролью `member`.

Старые проекты без владельца появятся в API после локального назначения.
См. [ADR BE-001](BE-001_ADR.md).

## Приглашения и состав команды

Пути относительны к `/api/v1`. Проектные операции ниже используют префикс
`/projects/{project_id}`. Все операции требуют сессии, мутации также требуют
`X-Hakai-CSRF: 1`.

| Метод | Путь | JSON запроса | Успех |
|---|---|---|---|
| POST | `/projects/{project_id}/invitations` | `role`, необязательные `expires_in_seconds` и `max_uses` | `201 InvitationCreated` |
| GET | `/projects/{project_id}/invitations` | Без тела | `200 Invitation[]` |
| DELETE | `/projects/{project_id}/invitations/{invitation_id}` | Без тела | `204`, отзыв |
| POST | `/invitations/accept` | `{"token":"…"}` | `200 Membership` |
| GET | `/projects/{project_id}/members` | Без тела | `200 Membership[]` |
| PATCH | `/projects/{project_id}/members/{member_id}` | `{"action":"approve"}` | `200 Membership` |
| DELETE | `/projects/{project_id}/members/{member_id}` | Без тела | `204`, исключение или отклонение заявки |
| POST | `/projects/{project_id}/leave` | Без тела | `204`, выход или отзыв своей заявки |
| POST | `/projects/{project_id}/transfer-ownership` | `{"member_id":"…"}` | `200 Membership` нового тимлида |

`Invitation` содержит `id`, `project_id`, `author_id`, `role`,
`created_at`, `expires_at`, `revoked_at`, `max_uses`, `uses`.
Время передаётся в секундах Unix UTC. Роль приглашения — `member` или `mentor`.
Срок — 60–604800 секунд, по умолчанию сутки. Лимит — от 1 до 100, по умолчанию
одно использование. Только ответ создания `InvitationCreated` добавляет `token`.
Для передачи приглашения UI может собрать ссылку с токеном во фрагменте URL
и отправить его серверу в теле POST после входа. Удалите фрагмент из истории
браузера после извлечения. Не помещайте токен в параметры запроса, аналитику или логи.

`Membership` содержит `id`, `project_id`, `user_id`, `display_name`,
`role`, `state`. Приём приглашения создаёт заявку `pending` и учитывает
использование. Покажите состояние ожидания, пока тимлид не подтвердит заявку.
Возврат уже существующего активного или ожидающего членства сохраняет его
роль и не списывает ещё одно использование. Повтор по тому же действующему
токену возвращает текущее членство даже после исчерпания лимита этим принятием.
Просрочка или отзыв прекращают новые принятия. Уже поданную заявку тимлид
может одобрить или отклонить отдельно. После выхода или исключения требуется
новое приглашение, по которому этот пользователь ещё не подавал заявку.

Используйте идентификатор `Membership.id` в действиях с командой. Поля
`Project.team[].role` и `Task.assignee` остаются прежними рабочими данными.
Совпадение имени не устанавливает связь между `Task.assignee` и членством.
Выход и исключение сохраняют задачи, материалы и результаты в исходном виде.

Для поддельного, просроченного, отозванного или исчерпанного приглашения ответ
одинаков: `404 invitation_unavailable`. Для чужого проекта или вложенного
объекта возвращается `404 not_found`, при недостаточных полномочиях внутри
проекта — `403 forbidden`. Попытка убрать действующего тимлида даёт
`409 teamlead_required`, неподходящий преемник — `409 invalid_successor`.
После передачи обновите состав и доступные действия. При `404` ранее
открытого проекта обновите список и уберите его рабочие данные из состояния UI.

## Проекты

| Метод | Путь | Тело / параметры | Успех |
|---|---|---|---|
| POST | `/projects` | `ProjectCreate` | `201 Project` |
| GET | `/projects` | `offset=0`, `limit=100` (1–100) | `200 Project[]` |
| GET | `/projects/{project_id}` | — | `200 Project` |
| PATCH | `/projects/{project_id}` | `name`, `description`, `team` | `200 Project` |
| DELETE | `/projects/{project_id}` | — | `204`, удаляет также все данные проекта |

`ProjectCreate`:

```json
{
  "name": "Тренер команды",
  "description": "Помощник для работы над учебным проектом",
  "team": [
    {"name": "Денис", "role": "Backend"},
    {"name": "Айдар", "role": "Backend"}
  ]
}
```

Обязательно только `name` (название продукта). `description` по умолчанию
`""`, `team` — `[]`. Можно передать `event` при создании проекта.
До 50 участников, имена уникальны. `Project` дополнительно содержит
`id`, `created_at`, `updated_at`, `event`, `event_version`. В PATCH пропущенные поля сохраняются,
явный `null` для этих полей запрещён. Удаление человека из старого массива
`team` проверяет только задачи со старым текстовым назначением, у которых
ещё нет стабильной связи. Управление доступом производится через `members`.

## Лобби, анкеты навыков и персонаж

Пути относительны к `/api/v1`. Для всех операций нужна сессия, для записи
дополнительно нужен `X-Hakai-CSRF: 1`.

| Метод | Путь | Кто может вызвать | Результат или тело записи |
|---|---|---|---|
| GET | `/projects/{id}/lobby` | Активное членство | Снимок лобби |
| PUT | `/projects/{id}/event` | Тимлид | `{expected_version,event}` → `Project` |
| POST | `/projects/{id}/lobby/confirm-team` | Тимлид | `{expected_version,reason?}` → снимок лобби |
| GET | `/projects/{id}/membership/me` | Пользователь с собственной записью членства | `{id,project_id,role,state}` |
| GET / PUT | `/projects/{id}/skills/me` | Активный участник или тимлид | `{expected_version,data}` при записи, `{version,complete,data}` в ответе |
| GET | `/projects/{id}/skills` | Тимлид | Анкеты активных участников и тимлида, с `membership_id` и без `private_constraints` |
| GET / PUT | `/users/me/avatar` | Текущий пользователь | `{expected_version,data}` при записи, `{version,data}` в ответе |

`event` содержит `team_name`, `event_name`, `expected_participants` (1–50),
`starts_at`, `submission_deadline`, `defense_at`, `timezone` и `constraints`.
Время передаётся в ISO 8601 со смещением и возвращается в UTC. `timezone`
принимает IANA-идентификатор (например, `Asia/Yekaterinburg`). Он используется
для отображения, а порядок дат проверяется по абсолютному времени. Сдача и
защита не могут быть раньше начала. Из двух независимых сроков защита может
быть раньше или позже сдачи. Старые проекты возвращают `null` для
неизвестных значений и `event_version: 0`. `PUT /event` заменяет объект целиком
и сравнивает `expected_version` с `event_version`.

Снимок возвращает `project`, `lobby_version`, `expected_participants`,
`active_participants` (включает тимлида, исключает менторов),
`pending_count` (число только для тимлида, иначе `null`), `members`
с аватаром и `skills_complete`, `mentor_connected`, `confirmation_status`,
`confirmation`, `missing_event_fields`, `composition_conditions` и
`missing_conditions`. Для ментора `skills_complete` равен `null`.
Состояния подтверждения — `unconfirmed`, `confirmed`, `needs_review`.
Для подтверждения пришлите текущий `lobby_version`. Если ожидаемое количество
не задано, участников меньше ожидаемого или есть незаполненная анкета, нужна
причина. Тимлид видит причину, остальные получают `null`. Активные изменения
состава, передача прав, правка имени продукта, параметров мероприятия или
планировочных данных анкеты требуют пересмотра. Заявка сама по себе и
косметические изменения аватара не меняют версию подтверждения. Ментор
необязателен. Поля `case_status`, `case_analysis_status`, `requirements_status`
в BE-003 равны `unavailable`. `ready_for_planning` равен `false`.

Анкета — самооценка, без баллов. `hackathon_experience`, `technical_level`
и `ai_experience` принимают `none`, `beginner`, `intermediate` или `advanced`.
Для заполненности нужны все три ответа, хотя бы одно `preferred_directions`
и явно указанная `availability` (список `{start,end}`; `[]` означает отсутствие
доступного времени). Интервалы в ISO 8601 со смещением не пересекаются и
укладываются между известными началом и сдачей. Если окно мероприятия
позже изменено, старые интервалы остаются в анкете, а её готовность
пересчитывается. Дополнительные списки: `programming_languages`,
`development_tools`, `design_tools`, `analytical_skills`, `research_skills`,
`presentation_skills`, `organizational_skills`, `learning_goals`. Черновик
сохраняется через тот же PUT. `planning_constraints` видит тимлид.
`private_constraints` возвращается только автору. Лобби показывает
только статус заполнения.

Аватар хранится отдельно от проекта. Поля `body`, `eyes`, `expression`,
`accessory` содержат короткие идентификаторы вида `base`, `neutral`.
`color` использует формат `#RRGGBB`. По умолчанию доступны
`base`, `#A3B5A2`, `base`, `neutral` и `null` соответственно.
Названия визуальных вариантов предварительные, UI может отображать
базовый вариант для неизвестных значений.

У анкет и аватаров первоначальная версия `0`. При `409 version_conflict`
перечитайте ресурс и предложите пользователю перенести правки. PUT принимает
весь объект. После перезагрузки пользователь с заявкой может прочитать
`membership/me` по ID проекта из ответа принятия приглашения. Этот маршрут
не возвращает данные проекта. Фронтенд может периодически перечитывать
снимок через GET.

## Материалы этапов

| Метод | Путь | Тело | Успех |
|---|---|---|---|
| GET | `/projects/{id}/artifacts/{kind}` | — | `200 Artifact`, `404` до первого сохранения |
| PUT | `/projects/{id}/artifacts/{kind}` | `{data: object, expected_version: integer}` | `200 Artifact` |

`kind`: `idea`, `research_plan`, `user_research`, `smarter`, `canvas`, `story_map`.
Сохраняется целый документ; PUT заменяет содержимое, пропущенные поля получают
значения по умолчанию. Частичное редактирование выполняется клиентом: GET →
изменение документа → PUT. Черновики могут быть неполными.

Первое сохранение:

```json
{
  "expected_version": 0,
  "data": {"problem": "Студентам сложно планировать", "ideal_result": "Команда умеет планировать"}
}
```

Ответ:

```json
{
  "project_id": "uuid",
  "kind": "idea",
  "data": {
    "problem": "Студентам сложно планировать",
    "target_audience": "",
    "ideal_result": "Команда умеет планировать",
    "solutions": [],
    "advantages": [],
    "disadvantages": [],
    "selected_idea": "",
    "value": ""
  },
  "version": 1,
  "updated_at": "2026-12-03T00:00:00+00:00"
}
```

При следующем PUT передавайте полученную `version` как `expected_version`.
Если версия изменилась, сервер возвращает `409 version_conflict` без перезаписи.

Состав `data` по этапам (поля необязательны, кроме явно указанных вложенных полей):

| kind | Поля |
|---|---|
| `idea` | `problem`, `target_audience`, `ideal_result`, `selected_idea`, `value` — тексты; `solutions`, `advantages`, `disadvantages` — строки[] |
| `research_plan` | `objectives`, `methods`, `steps` — строки[]; `target_audience` — текст; `hypotheses` — гипотезы[] |
| `user_research` | `interview_questions`, `survey_questions`, `needs`, `problems` — строки[]; `conclusions` — текст; `observations` — наблюдения[] |
| `smarter` | `goals` — цели[] |
| `canvas` | `problem`, `target_audience`, `solution`, `value` — тексты; `goals`, `resources`, `constraints`, `risks`, `success_criteria` — строки[] |
| `story_map` | `activities` — группы историй[] |

Гипотеза:

```json
{
  "statement": "Командам нужен помощник планирования",
  "validation_criteria": "Указанный командой критерий проверки",
  "status": "unverified",
  "evidence": ""
}
```

Обязательно `statement`. Статусы: `unverified` (по умолчанию), `confirmed`,
`rejected`. Для последних двух нужен непустой `evidence`.

Наблюдение:

```json
{
  "method": "interview",
  "source": "Обезличенные заметки команды",
  "findings": "Сюда вручную вводятся реальные результаты",
  "recorded_on": "2026-12-03"
}
```

Обязательны `method`, `source`, `findings`; `recorded_on` — дата или null.
Метод: `interview`, `survey`, `observation`, `other`. До 200 наблюдений.
Нельзя сохранять `needs`, `problems` или `conclusions` без наблюдений (422).
Сервер проверяет наличие источников; достоверность внесённых человеком данных
должна проверять команда.

Цель:

```json
{
  "title": "Показать MVP",
  "specific": "Реализовать ручной цикл проекта",
  "measurable": "Все обязательные этапы доступны через API",
  "achievable": "Работа распределена между участниками",
  "relevant": "Соответствует кейсу",
  "time_bound": "2026-12-10",
  "evaluate": "Проверить сценарий по чек-листу",
  "revise": "Пересмотреть цель на Retro"
}
```

Обязательно только `title`; `time_bound` — дата/null, остальные поля — тексты.
E = Evaluate, R = Revise — предварительная трактовка, которую команда должна
сверить с методическими материалами организаторов.

Story Map:

```json
{
  "activities": [{
    "name": "Планирование",
    "stories": [{
      "id": "story-1",
      "role": "Студент",
      "action": "Создать проект",
      "benefit": "Начать командную работу",
      "priority": "high",
      "acceptance_criteria": ["Проект сохранён и доступен после перезапуска"]
    }]
  }]
}
```

В группе обязателен `name`; в истории — `id`, `role`, `action`, `benefit`.
Приоритет по умолчанию `medium`. ID истории задаёт клиент; он уникален в карте
проекта. До 50 групп, до 100 историй в группе. Удаление/смена ID уже связанных
с задачами историй даёт `409 story_in_use`: сначала удалите связанные задачи.
Генерация бэклога не переписывает существующие задачи.

## Бэклог

| Метод | Путь | Тело / параметры | Успех |
|---|---|---|---|
| POST | `/projects/{id}/tasks` | `TaskCreate` | `201 Task` |
| GET | `/projects/{id}/tasks` | Необязательный фильтр `status` | `200 Task[]` |
| PATCH | `/projects/{id}/tasks/{task_id}` | Изменяемые поля задачи | `200 Task` |
| PUT | `/projects/{id}/tasks/{task_id}/assignment` | `{expected_version,assignee_membership_id}` | `200 Task` |
| DELETE | `/projects/{id}/tasks/{task_id}` | — | `204` |
| POST | `/projects/{id}/backlog/from-story-map` | Без тела | `200 {created: Task[]}` |

`TaskCreate`:

```json
{
  "title": "Создать API проекта",
  "description": "Реализовать сохранение проекта",
  "priority": "high",
  "status": "todo",
  "assignee": "Денис",
  "acceptance_criteria": ["POST /projects сохраняет проект"],
  "story_id": null
}
```

Обязательно `title`. По умолчанию: описание `""`, приоритет `medium`, статус
`todo`, ответственный/null, критерии `[]`, история/null. `story_id`, если задан,
должен присутствовать в карте этого проекта; одна история порождает одну задачу.
Ответ дополнительно содержит `id`, `project_id`, `sprint_id`/null,
`created_at`, `updated_at`.

Приоритет: `critical`, `high`, `medium`, `low` (в этом порядке выдаёт список).
Статус: `todo`, `in_progress`, `review`, `done`.
PATCH меняет `title`, `description`, `priority`, `status`, `assignee` и
`acceptance_criteria`. `assignee` поддерживается для старых задач со
старым массивом `team`. Новое стабильное назначение создаётся через
`TaskCreate.assignee_membership_id` или PUT назначения. Одновременная
передача обоих полей при создании запрещена.

Только тимлид может назначить активного `teamlead` или `member` своего проекта
по `Membership.id`. Ответ задачи содержит `assignee_membership_id`,
`assignment_version` (0 до первого стабильного назначения) и
`needs_assignment`. Для снятия назначения через PUT передайте
`assignee_membership_id: null`. PATCH старого `assignee` после первого
стабильного назначения возвращает `409 use_assignment_endpoint`.
Историческое имя сохраняется, даже когда задача получила стабильное назначение.
UI показывает стабильное членство и `needs_assignment` отдельно от старого имени.

При выходе исполнителя незавершённые задачи отображаются без активного
назначения, завершённые сохраняют ID исполнителя. Переоткрытая задача
с завершившимся назначением требует нового исполнителя. Повторное вступление
сохраняет ID членства и не возобновляет старые назначения. Членство в
спринте изменяется через план спринта.

Удаление задачи, когда она есть в плане спринта, даёт 409. Из планируемого
спринта её можно исключить через PUT плана. История завершённого спринта сохраняется.
Генерация из карты создаёт только недостающие задачи; повторный вызов возвращает
пустой `created`. Существующие статусы, назначения и приоритеты не перезаписываются.

## Спринты

| Метод | Путь | Тело | Успех |
|---|---|---|---|
| POST | `/projects/{id}/sprints` | `SprintCreate` | `201 Sprint` |
| GET | `/projects/{id}/sprints` | — | `200 Sprint[]` |
| PUT | `/projects/{id}/sprints/{sprint_id}` | Целый `SprintCreate` | `200 Sprint` |
| PATCH | `/projects/{id}/sprints/{sprint_id}/status` | `{status: "active"}` или `{status: "completed"}` | `200 Sprint` |

План:

```json
{
  "name": "Спринт 1",
  "goal": "Показать работающий цикл проекта",
  "start_date": "2026-12-03",
  "end_date": "2026-12-10",
  "task_ids": ["uuid-задачи"],
  "expected_results": ["Рабочий API"],
  "agent_instructions": [{
    "task_id": "uuid-задачи",
    "prompt": "Реализуй API согласно docs/API.md",
    "input_data": "Согласованные контракты",
    "constraints": ["Не меняй стек", "Не добавляй платные сервисы"],
    "expected_result": "Код и инструкция по проверке",
    "verification": ["Пройти ручной сценарий", "Запустить тесты"]
  }]
}
```

Обязательны `name`, `goal`, `start_date`, `end_date`. Списки по умолчанию пустые.
Конец не раньше начала. До 200 уникальных задач и 200 инструкций. Инструкция
обязательно содержит `task_id`, `prompt`, `expected_result`, непустой
`verification`; указывает на задачу этого спринта, не более одной инструкции
на задачу. Реальный запуск внешних агентов не выполняется.

`Sprint` дополнительно: `id`, `project_id`, `status`, `result`/null,
`created_at`, `updated_at`.

Состояния: `planned → active → completed`. Обратные/повторные переходы — 409.
В проекте один активный спринт. Пустой спринт можно сохранить, но нельзя начать.
Нельзя включить чужую задачу, выполненную задачу или задачу другого незавершённого
спринта. Все изменения плана и назначений транзакционные.

План меняется только в `planned`. Если новые даты исключают сохранённый Daily, сервер возвращает `409 daily_outside_plan`. По завершении сохраняется снимок `result`
с фактическим прогрессом на момент закрытия; незавершённые задачи освобождаются
для следующего спринта. Старый снимок от их дальнейших изменений не меняется.
Если после закрытия спринта команда возвращает выполненную задачу в работу,
сервер сбрасывает её `sprint_id` в `null`. Задачу можно включить в новый спринт,
а прежний спринт сохраняет исходный список задач и итоговый процент.

## Daily, Demo, Retro

| Метод | Путь | Тело | Успех |
|---|---|---|---|
| POST | `/projects/{id}/ceremonies/{kind}` | `CeremonyWrite` | `201 Ceremony` |
| GET | `/projects/{id}/ceremonies/{kind}` | — | `200 Ceremony[]` |
| PUT | `/projects/{id}/ceremonies/{kind}/{ceremony_id}` | Целый `CeremonyWrite` | `200 Ceremony` |

`kind`: `daily`, `demo`, `retro`. Общая оболочка:

```json
{
  "sprint_id": "uuid-спринта",
  "occurred_on": "2026-12-03",
  "data": {"member": "Денис", "completed": ["Создал API"], "planned": ["Подключить ИИ"], "blockers": []}
}
```

Все три поля обязательны. Спринт должен относиться к проекту, дата Daily — входить
в его интервал. Demo/Retro могут быть записаны после спринта.
Ответ добавляет `id`, `project_id`, `kind`, `created_at`.
Это записи команды; сохранение Daily/Demo не меняет статусы задач автоматически.

| kind | Поля data |
|---|---|
| `daily` | Обязательный `member` (участник команды); `completed`, `planned`, `blockers` — строки[] |
| `demo` | `delivered`, `acceptance_checks`, `demonstration_plan`, `feedback` — строки[] |
| `retro` | `successes`, `problems`, `root_causes`, `actions` — строки[] |

Все списки по умолчанию пустые.

## Прогресс

`GET /projects/{id}/progress` → 200:

```json
{
  "project_id": "uuid",
  "total": 2,
  "done": 1,
  "unfinished": 1,
  "completion_percent": 50.0,
  "by_status": {"todo": 1, "in_progress": 0, "review": 0, "done": 1},
  "current_sprint": {
    "sprint_id": "uuid",
    "total": 2, "done": 1, "unfinished": 1, "completion_percent": 50.0,
    "by_status": {"todo": 1, "in_progress": 0, "review": 0, "done": 1}
  },
  "blockers": [],
  "saved_artifacts": ["idea", "canvas"],
  "missing_data": []
}
```

Процент — `done / total × 100`, два знака после запятой. При отсутствии задач
`completion_percent: null` и сообщение в `missing_data`. Активного спринта нет —
`current_sprint: null`. `blockers` берутся из последнего Daily каждого участника
активного спринта (по дате, затем времени создания); новый Daily с пустым списком
закрывает прежние препятствия этого участника. `saved_artifacts` отмечает наличие
сохранённого документа, а не подтверждённую готовность этапа.

## ИИ-тренер

| Метод | Путь | Тело | Успех |
|---|---|---|---|
| POST | `/projects/{id}/coach` | `{mode, message}` | `200 CoachReply` |
| GET | `/projects/{id}/coach` | — | `200 CoachReply[]` |

Режимы: `idea`, `research_plan`, `user_research`, `smarter`, `canvas`, `story_map`,
`backlog`, `sprint`, `daily`, `demo`, `retro`, `progress`.
Оба поля обязательны, `message` — непустой текст до 10 000 символов.

```json
{"mode": "canvas", "message": "Проверь согласованность Canvas и объясни слабые места"}
```

Ответ содержит `id`, `project_id`, `mode`, `message`, `created_at`, `base_version` и `advice`:

```json
{
  "summary": "Объяснение тренера",
  "recommendations": ["Конкретное предложение с обоснованием"],
  "questions": ["Уточняющий вопрос"],
  "warnings": [],
  "draft": null
}
```

`draft` разрешён только для шести материалов и проверяется их Pydantic-схемой;
для остальных режимов рекомендации текстовые. Это предложение, не изменение
проекта. Клиент показывает черновик, даёт исправить и явно сохраняет через PUT
материала. Передайте `base_version` из ответа тренера как `expected_version`.
Это версия документа на момент запроса к модели (0 для нового документа).
Поля верхнего уровня, которые модель пропустила, сохраняют значения из этого
снимка. Если модель вернула список, он заменяет соответствующий список целиком.
При 409 покажите пользователю актуальный материал для сравнения и повторного
редактирования. Для старых записей истории и советов без черновика сервер
возвращает `base_version: null`. У старого черновика сначала сравните содержимое
с текущим материалом. Сохранение бэклога/спринта требует
отдельного явного действия пользователя.

Контекст включает проект, все материалы, задачи, спринты, встречи и фактический
прогресс. Ключи/настройки сервера в него не включаются. Контекст более 80 000
символов отклоняется (413), не обрезается молча. При генерации исследований
наблюдения берутся только из уже сохранённых данных, новые наблюдения от ИИ
не принимаются. У новой гипотезы или у предложения с изменённым критерием
проверки статус `unverified`. Черновик сохраняет внесённые командой
гипотезы с доказательствами, даже если модель пропустила их в списке.

Без ключа/модели — `503 ai_not_configured`. Неудачные ответы не попадают в историю.
Для 429 сервер возвращает `Retry-After: 60` — консервативная пауза, не гарантия
восстановления внешней квоты.

## Ошибки

Единая оболочка (содержимое запроса и секреты в ошибках не возвращаются):

```json
{
  "error": {
    "code": "validation_error",
    "message": "Проверьте введённые данные.",
    "details": [{"location": ["body", "name"], "message": "...", "type": "string_too_short"}]
  }
}
```

`details` присутствует только при ошибках валидации. Для вложенного `data`
`location` начинается с поля его внутренней схемы.

| HTTP | Основные коды |
|---|---|
| 404 | `not_found` (нет сущности или она принадлежит другому проекту), `http_error` (нет маршрута) |
| 409 | `version_conflict`, `daily_outside_plan`, `duplicate_story`, `story_in_use`, `task_in_sprint`, `task_already_planned`, `task_already_done`, `sprint_locked`, `invalid_transition`, `empty_sprint`, `active_sprint_exists`, `missing_story_map`, `data_conflict` |
| 413 | `ai_context_too_large` |
| 422 | `validation_error`, `duplicate_member`, `unknown_assignee`, `unknown_story`, `outside_sprint` |
| 429 | `ai_rate_limited` |
| 500 | `internal_error` |
| 502 | `ai_invalid_response` |
| 503 | `ai_not_configured`, `ai_model_not_free`, `ai_unavailable`, `database_unavailable` |
| 504 | `ai_timeout` |

Сервер не делает автоматических повторов ИИ-запросов и не меняет модель.
