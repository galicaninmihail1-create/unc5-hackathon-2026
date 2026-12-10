# Изменения API BE-007 относительно BE-006B

Сравнение выполнено по схемам работающего приложения. [BE-006B](OPENAPI_BE-006B_FINAL.json) · [BE-007 Final](OPENAPI_BE-007_FINAL.json) · [API](API.md).

| Схема | Пути | Операции | Схемы данных |
|---|---:|---:|---:|
| BE-006B | 84 | 98 | 136 |
| BE-007 Final | 110 | 132 | 194 |

Проверено 194 уникальных внутренних ссылок. Удалённых операций 0. Обязательный CSRF описан для 67 из 67 операций записи.

## Добавленные операции

Пути в таблице начинаются с `/api/v1/projects/{project_id}`.

| Метод | Путь |
|---|---|
| GET | `/contracts` |
| GET | `/plan/milestones/{milestone_id}` |
| GET | `/plan/milestones/{milestone_id}/confirmations` |
| POST | `/plan/milestones/{milestone_id}/confirmations` |
| GET | `/plan/tasks/{task_id}` |
| GET | `/plan/tasks/{task_id}/blockers` |
| POST | `/plan/tasks/{task_id}/blockers` |
| POST | `/plan/tasks/{task_id}/blockers/{blocker_id}/resolve` |
| GET | `/plan/tasks/{task_id}/history` |
| GET | `/plan/tasks/{task_id}/results` |
| POST | `/plan/tasks/{task_id}/results` |
| POST | `/plan/tasks/{task_id}/transitions` |
| GET | `/requirements/verification` |
| GET | `/requirements/{requirement_id}/confirmations` |
| POST | `/requirements/{requirement_id}/confirmations` |
| GET | `/results/{revision_id}` |
| POST | `/results/{revision_id}/attachments` |
| GET | `/results/{revision_id}/attachments/{evidence_id}` |
| GET | `/results/{revision_id}/critical-review` |
| POST | `/results/{revision_id}/critical-review` |
| POST | `/results/{revision_id}/critical-review/decisions` |
| GET | `/results/{revision_id}/evidence` |
| POST | `/results/{revision_id}/evidence` |
| GET | `/results/{revision_id}/reviews` |
| POST | `/results/{revision_id}/reviews` |
| GET | `/results/{revision_id}/technical-context` |
| GET | `/technical-workspace` |
| POST | `/technical-workspace/resources` |
| GET | `/technical-workspace/resources/{resource_id}` |
| POST | `/technical-workspace/resources/{resource_id}/approve` |
| GET | `/technical-workspace/resources/{resource_id}/revisions` |
| POST | `/technical-workspace/resources/{resource_id}/revisions` |
| GET | `/technical-workspace/revisions/{revision_id}` |
| GET | `/technical-workspace/revisions/{revision_id}/impact` |

## Изменившиеся существующие операции

- `GET /api/v1/projects/{project_id}/artifacts/{kind}`
- `GET /api/v1/projects/{project_id}/proposals`
- `GET /api/v1/projects/{project_id}/proposals/{proposal_id}`
- `POST /api/v1/projects/{project_id}/plan/tasks/{task_id}/start`
- `POST /api/v1/projects/{project_id}/proposals/{proposal_id}/accept`
- `POST /api/v1/projects/{project_id}/proposals/{proposal_id}/reject`
- `PUT /api/v1/projects/{project_id}/artifacts/{kind}`

Общие схемы с изменениями: `Milestone`, `PassportWrite`, `PlanTask`, `PlannedTask`, `WorkingMilestone`.


## Рабочие операции и совместимость

| Ресурс | Что меняется для клиента |
|---|---|
| План и задачи | Для новой логики используйте `GET /plan`, `GET /tasks/me` и детали задачи. `status=blocked` вычисляется по причинам. `execution.work_status` хранит рабочее состояние. `review`, `deferred` и `canceled` входят в рабочую модель. Утверждённый снимок остаётся историческим. `/start` сохраняет старое тело, его `Idempotency-Key` необязателен |
| Переходы | `expected_version`, требуемые `result_id` и `result_version`, условные `reason`, `review_id` или `critical_review`. Сервер проверяет право и основания `complete`. Причина отказа в `error.code` и `actions` |
| Результаты, доказательства, отзывы | Работают на точных редакциях. UUID критериев выдаёт рабочая карточка. Записи возвращают `{id,task_version}`. Открывайте новый GET перед следующим значимым действием. Повторный запрос возвращает историческую квитанцию после проверки полномочий |
| Вложение | POST принимает `application/octet-stream` и query `filename,criterion_id,expected_version`. Ошибки 413 и 415 типизированы. Скачивание — отдельный GET с `Content-Disposition`, `nosniff` и `no-store` |
| Критический анализ | Фоновый `result_review` использует общую очередь. Аналитическое предложение содержит выводы по критериям. Оно рассматривается человеком в рабочем контуре. Общий `/proposals/{id}/accept` его отклоняет |
| Требования и точки | Подтверждение требования принимает точную редакцию, метод и доказательства. Точка принимает версию плана, результаты, критерии, артефакты и подтверждения требований. Для отмеченной точки нужны текущие `integration_run_ids`. Итоговая точка `integration_scope=final` требует `main_flow` |
| Технические редакции | Записи типизируются через `data.kind`. Согласование принимает точную редакцию и текущую версию ресурса. Кандидат не меняет действующее основание. Поздняя техническая связь результата имеет `basis_provenance=historical_annotation` и не входит в проверенное основание |
| Ошибки и доступ | Cookie-сессия плюс `X-Hakai-CSRF: 1` для записи. Новые значимые записи требуют `Idempotency-Key`. Типовые ответы — 401, 403, 404, 409 и 422 в общей оболочке. Истории используют ограниченные `limit` и `offset`. Ментор получает ограниченные сведения назначенной задачи |

Маршруты BE-006B сохранились. Клиенту, который декодирует рабочие задачи
через фиксированный enum или рассматривает `status` как единственный
источник состояния, потребуется обновление.

## Примеры запросов

Пути начинаются с `/api/v1/projects/{project_id}`. Для примеров записи
используйте cookie-сессию и заголовки `Content-Type: application/json`,
`X-Hakai-CSRF: 1`, `Idempotency-Key`. Указанные UUID заменяются значениями
полученных редакций.

`POST /plan/tasks/{task_id}/transitions` передаёт точную редакцию.

```json
{
  "action": "submit_for_review",
  "expected_version": 8,
  "result_id": "00000000-0000-4000-8000-000000000001",
  "result_version": 2
}
```

`POST /results/{revision_id}/reviews` фиксирует человеческое решение.

```json
{
  "expected_version": 9,
  "criterion_id": "00000000-0000-4000-8000-000000000002",
  "decision": "confirmed",
  "verification_kind": "documented_check",
  "method": "Повторил локальный HTTP-запрос",
  "reason": "Получил ожидаемое значение",
  "evidence_ids": ["00000000-0000-4000-8000-000000000003"]
}
```

`POST /technical-workspace/resources/{resource_id}/approve` меняет
действующую редакцию.

```json
{
  "expected_version": 2,
  "revision_id": "00000000-0000-4000-8000-000000000004",
  "reason": "Версия согласована с ответственным за компонент"
}
```

## Статус подключённых компонентов

- Рабочее дерево содержит frontend `frontend/src/service.ts` из `0910de5`.
  Локальный ref `origin/feature/integration` (`e1e1f34`) содержит тот же файл. API-обёртка использует относительный `/api/v1` и поэтому может
  передать cookie по same-origin при наличии сессии. В коде нет входа,
  добавления CSRF и идемпотентности. Подключены старые данные проектов,
  документы и `/coach`. Для BE-007 нужны DTO рабочей карточки,
  доказательств, требований, точек, квитанций и технического контура.
  Локальный ref `origin/feature/frontend` (`3e07879`) проверен без
  переключения. Его сервис хранит рабочее пространство в localStorage.
- Backend-ветка содержит `GigaChatProvider`, общий Hako worker и
  `result_review`. Локальный ref `origin/raspadAI` (`7aed376`) содержит
  прежний `OpenRouterProvider.advise` и не содержит worker BE-007.
  Интеграционную работу AI проверяют на согласованных settings и
  контракте GigaChat backend-ветки. Действующий worker проверен с fake.
  Настоящий провайдер относится к отдельной приёмке.
- Участок frontend отвечает за auth, CSRF, клиенты по OpenAPI и
  отображение доменных ошибок. Backend обеспечивает DTO и сценарий
  проверки. AI отвечает за провайдера и качество ответа. После
  подключения QA проходит тот же путь в двух браузерных сессиях.
  В локальном окружении есть Node, а `npm` и `frontend/node_modules`
  отсутствуют. Браузерную и продуктовую интеграцию предстоит проверить.
