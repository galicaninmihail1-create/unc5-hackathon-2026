# API hakai. 2.2 — проект контракта

Фактический срез — `ab06415`, базовый префикс `/api/v1`. Проектные изменения ниже требуют согласования до реализации. [OpenAPI текущего бэкенда](OPENAPI_BE-006B.json) · [Ручная документация](API.md).

## Фактический контракт

98 операций на 84 путях. Полный инвентарь методов, вариантов тела, заголовков, security и схем — ниже и в OpenAPI. В ряде маршрутов ответ FastAPI типизирован как `dict` или `list`. Поэтому, например, успешный `GET /plan` не содержит машинного полного DTO, хотя поля определены фактическим ответом и перечислены в [API.md](API.md#рабочий-план-hakai). `PlannedTask` публикуется для `GET /tasks/me` и `POST /plan/tasks/{id}/start`, но не для вложенного рабочего списка `GET /plan`. `SessionCookie` отражена в OpenAPI. Разграничение ролей, обязательность CSRF и часть реально возвращаемых `401/403/413/429` представлены неполно. Например, в `/case/upload` нет документированного 413 в машинной схеме, а для части плановых операций схемы ошибок не перечисляют 401/403. Правила из серверных зависимостей и бизнес-кода применяются независимо от формальной спецификации.

### Правила доступа и передачи

- Cookie сессии `__Host-hakai_session` в HTTPS-конфигурации. Локальный loopback с `AUTH_SECURE_COOKIE=false` использует `hakai_session`. Обе сессии HttpOnly и SameSite Lax. Формат токена внутренний. Логин и регистрация возвращают `User {id,username,display_name}`; пароль и хэш сессии никогда не являются полями ответа. При отсутствии сессии 401.
- `X-Hakai-CSRF: 1` передаётся на мутациях, включая login/logout. При наличии `Origin` сервер проверяет его по точному allowlist. Same-origin proxy использует стандартные cookies fetch. Для выделенного same-site API нужен `credentials: include` и согласованный CORS; cross-site схема размещения требует отдельного решения.
- Активный член видит только назначенные проекты. Тимлид меняет план/кейс/состав. Участник меняет собственную анкету и начинает свою рабочую задачу. Ментор читает общий план назначенного проекта, но не получает чужие личные данные и не становится исполнителем. `GET /tasks/me` требует тимлида или участника; lead может начать доступную назначенную задачу. Роль перепроверяется внутри транзакции.
- `GET /skills` отдаёт тимлиду планировочные анкеты без `private_constraints`. `planning_constraints` доступны в teamlead-view, но оба поля исключены из Hako; `GET /skills/me` включает собственные поля. Контекст провайдера формируется на сервере. Cookies, пароли, хэши секретов, токены приглашений и файлы других проектов не публикуются через списки. Созданный инвайт возвращает выданный токен уполномоченному автору по контракту приглашений; последующие списки хранят публичные сведения о приглашении.
- Меняющиеся агрегаты используют `expected_version`; 0 для первой редакции. Редакции плана/кейса имеют UUID источника, время UTC и отдельно возрастающий номер версии. Граф черновика использует `local_id`, рабочие ссылки — стабильный UUID задачи/членства. RFC 3339/ISO 8601 со смещением на входе, UTC (`Z` или `+00:00`) в новых ответах; legacy спринты содержат календарные даты.
- `Idempotency-Key` длиной 1–100 ASCII-символов, допустимы буквы, цифры и `._:-` для плановых генерации, approve и применения proposal. По тому же ключу и телу — тот же результат/ID, при другом теле — 409 `idempotency_conflict`. Рабочий план с того же draft не материализуется повторно с новым ключом. Старт задачи контролируется её версией.
- Ошибки имеют форму `{error:{code,message,details?}}`. В частности 403 `forbidden|csrf_rejected`, 404 `not_found` для закрытого/чужого проекта, 409 `version_conflict|plan_stale|proposal_stale|plan_invalid|unmet_dependencies|plan_task_protected`, 413 предел тела/контекста, 422 ошибки полей или типизации, 429 ограничение с `Retry-After` при применимом лимите, 503 ожидаемые ошибки инфраструктуры. Код `plan_invalid` сопровождается диагностикой из `GET /plan` или `POST /plan/validate`, а не новым рабочим графом.

### Что получает клиент планирования в текущем API

| Метод и путь относительно проекта | Вход | Фактический успех и особенности |
|---|---|---|
| GET `/plan` | Сессия | `{ready_for_planning,passport_id,draft,approved,validation_status,generation,needs_review,ready_for_execution,task_count,tasks,milestones,validation}`. Согласованный read tx. Текущий `validation` относится к видимой версии, может быть историческим при `needs_review` |
| PUT `/plan/draft` | `{expected_version,passport_id,reason,plan:{tasks,milestones?,reservations?}}` | `PlanRevision` фактической формы `{id,project_id,passport_id,version,state,draft_id,author_id,created_at,reason,basis,data,validation,risk_reason,source}`. Невалидный с точки зрения домена черновик сохраняется с диагностикой |
| POST `/plan/generate` | `{case_version_id,force?}` + ключ | 202, job `plan_generation`. Рабочие задачи не создаются |
| POST `/plan/validate` | `{expected_version}` | `{status,errors,warnings,graph,schedule_feasible,workload,coverage}`. Результат перепроверяется при утверждении |
| POST `/plan/approve` | `{expected_version,reason,accepted_risk_reason?}` + ключ | Утверждённая неизменяемая редакция и транзакционная материализация. Рабочие UUID читаются через `GET /plan` |
| GET `/plan/versions` и `/{version_id}` | `limit,offset`; у детали необязательный `compare_to` | Метаданные либо снимок с diff по local_id |
| GET `/plan/graph`, `/plan/workload` | Сессия | Отчёт видимой версии, `version_id,needs_review,schedule_feasible` |
| GET `/tasks/me`; POST `/plan/tasks/{task_id}/start` | Сессия; для start `{expected_version}` | `PlannedTask[]` или `PlannedTask`. `status`, `version`, `assignment_version`, `depends_on`, `unmet_dependency_ids`, история |
| GET `/jobs[/{job_id}]`; POST `/jobs/{job_id}/cancel` | Область проекта, отмена тимлидом | Жизненный цикл задания и видимый ID предложения |
| GET `/proposals[/{proposal_id}]`; POST `/proposals/{proposal_id}/accept|reject` | Team view; решение тимлида. Accept `{expected_version,replace_draft?}`, reject `{reason}`, оба с ключом | Для плана `result.plan/result.validation`, `applied_plan_id` у принятого предложения. Отдельное утверждение обязательно |

Фактические названия: `GET /skills` и `GET/PUT /skills/me`, а не `/skills/team`. Граф и нагрузка возвращают местные ссылки из редакции, карточки связывают их с UUID через `local_id`. Виды текущего резерва — `integration|testing|submission`. Технические файлы и предложения API пока приходят из отдельных версионируемых ресурсов. В legacy `/progress` и `/tasks` плановые задачи исключены, legacy изменение рабочего UUID даёт 409.

### Реальный разрыв со SprintMind frontend

[frontend/src/service.ts](../frontend/src/service.ts) вызывает `/projects` без входа/предварительного `/auth/me`, отправляет JSON-мутации без CSRF, собирает членство из `project.team` по имени и загружает `/coach` совместно с Idea/Canvas. При отсутствии cookie загрузка workspace получает 401, а мутация без маркера — 403. Менторская роль не эквивалентна legacy истории coach. Клиент не загружает действующий `/plan` и `Membership.id`, не выполняет polling Hako и не использует новый статус задачи. Смена названия маршрута этого не устранит. Первый frontend-срез должен сделать обработку auth и CSRF, затем использовать новый план и jobs для hakai. отдельно от исторических SprintMind экранов. Клиентские mock полезны для подготовки интерфейса, техническая приёмка требует реальных HTTP запросов из двух браузерных сессий.

## Предлагаемое развитие DTO

Маршруты ниже относительны к проекту, кроме общего `/notifications`. Они дополняют существующий контракт. Имена, обязательность полей и порядок внедрения требуют ревью frontend/backend/AI.

| Группа | Предложенные маршруты и DTO | Инварианты |
|---|---|---|
| Plan и Task | Расширить `/plan/draft|validate|approve` совместимыми полями. `PlanRevision {id,version,sourceVersions,schedule,coverage,risks,viability}` в wire-формате с идущим по проекту snake_case. `coverage` содержит обязательность, цель, planned/unplanned, причину отсутствия покрытия, принятый риск, ссылки. `schedule` содержит UTC горизонты `submission_at,defense_at?`, абсолютные ориентиры, окна и активные минуты. `TaskCard {id,plan_id,version,assignee_membership_id,reviewer_membership_id,status,dependencies,unmet_dependency_ids,criterion_refs,result_revision_id?}`. Прочие команды — `POST /plan/tasks/{task_id}/transitions` с `expected_version,action,reason?`. Старый /start можно оставить как совместимую команду | Тот же рабочий UUID и роль по membership. Цикл/чужой ID блокируют. Частичный план имеет явные gaps, обязательность неизменна. `done` только по проверке результата. Никаких суммарных минут из календаря или оценок ускорения |
| Results и Reviews | `POST/GET /plan/tasks/{id}/results`, `GET /results/{revision_id}`, `POST /results/{revision_id}/reviews`. `ResultRevision {id,version,task_id,author_membership_id,claim,artifact_refs,criterion_reports,known_limits,submitted_at}`, `Evidence {id,kind,source,availability,sha256?}`, `CriterionReview {criterion_id,result_revision_id,reviewer_membership_id,decision,method,evidence_ids,reason,checked_at}` | Автор результата и фактически проверивший — разные поля. Чужой source, устаревшие версии и самоподтверждение вне политики отклоняются. GigaChat замечание хранится как предложение; ручной fallback показывает отсутствие независимой ИИ-проверки. Ссылка не подтверждает работоспособность |
| Progress и World | `GET /world`, согласованный `GET /plan/progress` либо проекция snapshot. `Progress {task_completion,mandatory_requirements,critical_results,defense_readiness}` с `{numerator,denominator,percent?,applicability,version}`; главы/точки/фокус читают факты. `PUT /world/focus/me` как отдельная preference | Нулевой знаменатель nullable, просроченные/отменённые отдельно. Процент и смена главы только по проверяемому основанию. Обе поверхности используют один статус workspace и один cursor |
| TechnicalWorkspace и ContractRevision | `GET/PUT /technical-workspace`, `POST /contracts`, `GET /contracts/{id}/revisions`, `POST /contracts/{id}/revisions/{version_id}/approve`. `TechnicalWorkspace {id,version,component_refs,stack,repositories,design_refs,run_instructions,integration_owner_membership_id,checks,artifact_refs}`. `ContractRevision {id,contract_id,version,owner_membership_id,target_components,format,digest,source_ref,approval}` | Ручные разрешённые ссылки и артефакты. Содержание является недоверенным материалом. Значимое изменение утверждается человеком, делает связанные пакеты устаревшими. Сквозная интеграция требует доказательства запуска конкретной версии |
| TaskPackage | `POST /plan/tasks/{id}/packages`, `GET /plan/tasks/{id}/packages/{id}`; форма запроса включает `task_version,tool_ref?,help_depth,context_version?`. Пакет с `id,version,state,tool_ref,source_versions,applicability,instructions,prompt,checks,report_template,known_limits`. Может вернуться ручной пакет 200 или 202 job | Только по запросу/фактической работе, кэш внутри одинаковых прав и версии контекста. Контракты, критерии, задача и инструмент инвалидируют связанные пакеты. Промпт копируется пользователем, внешнего запуска нет |
| AIJob и AIProposal | Переиспользовать `/jobs` и `/proposals`, расширить discriminated operation union. `AIJob {id,project_id,scope,requester_id,task_id?,context_version,operation,schema_version,prompt_version,state,attempts,deadline_at?,provider,usage,error_code?,proposal_id?}`. `AIProposal {id,job_id,context_version,validation_status,review_status,result,notices,source_refs,review?,applied_revision_id?}` | Серверная валидация, строгая привязка актуальных версий и полномочий, lease и cancel. Общий atomic ledger, защита резерва defense, null токены при неизвестном расходе. Личное предложение и сообщения доступны только своему principal или по явному делению |
| ProjectSnapshot и Events | `GET /snapshot`, `GET /events?after={cursor}&limit=...`. `ProjectSnapshot {project,version,event_cursor,mode,capabilities,launch,plan,progress,world,risks,mentor,defense}` с блоками по ACL. `ProjectEvent {seq,kind,occurred_at,actor_id?,object_ref,object_version,visibility,payload}`; клиент после разрыва перечитывает snapshot | seq увеличивается транзакционно, и опубликованное событие соответствует записи. Cursor непрозрачный для клиента, допускает серверный отказ «перечитать снимок» при устаревании. Персональный контент не включается в общий stream |
| Notifications | `GET /api/v1/notifications?project_id&cursor&unread`, `POST /api/v1/notifications/{id}/read`. `Notification {id,event_ref,project_id,recipient_membership_id,severity,state,created_at,read_at?,subject,action_ref}` | Recipient-only чтение, дедупликация event/recipient/kind. Запись, прочтение и внешняя доставка — отдельные факты. Серверное критическое уведомление независимо от Hako и анимации |

Дополнительные группы для согласования позже: guest/recover/bind, governance/approvals, tools/access, blockers/escalations, mentor questions, defense/submission, archive и exports. Для гостя нужен отдельный proof, для governance — утверждённые правила голосования и смены правил. Для отчётов/каталога используется ручной допустимый источник, произвольные URL с сервера не запрашиваются.

## Первый сквозной сценарий приёмки

1. Два реальных браузерных клиента входят в разные аккаунты, тимлид создаёт проект, участник принимает приглашение. Оба видят состояние лобби и свои права. Тимлид загружает кейс, fake Hako в локальном E2E создаёт предложение. В отдельной приёмке с разрешённым ключом измеряется реальный GigaChat.
2. Тимлид просматривает источники, подтверждает требования, роли, концепцию и паспорт, сверяет частичный план и утверждает по согласованному DTO. Второй клиент получает согласованный план и рабочие UUID. Клиент показывает 409 после конкурирующего редактирования и сохраняет локальный ввод для перепроверки.
3. Участник начинает задачу, кладёт тестовое свидетельство, человек проверяет точную версию результата. Два клиента видят одно изменение Kanban/карты и подтверждённый элемент чек-листа. Изменение контракта для следующей задачи создаёт видимую инвалидацию пакета. Восстановление соединения выполняется по cursor без дублирования событий.
4. Повторить критический срез с выключенным Hako, проверить ручной ввод и подтверждение, отсутствие фальшивых статусов и сохранность после перезапуска. QA сохраняет использованный OpenAPI, версии API и промптов, времена обновления, фактическое свидетельство запуска и ограничения.

## Полный инвентарь фактического OpenAPI

Таблица сформирована из сохранённого OpenAPI. «—» в теле означает отсутствие объявленного requestBody. Схемы встроенных объектов обозначены как inline. Полные схемы ответов и коды перечислены в [JSON](OPENAPI_BE-006B.json).

| Метод | Путь | Request body | Код успеха |
|---|---|---|---|
| GET | `/api/v1/health` | — | 200 |
| GET | `/api/v1/schemas` | — | 200 |
| POST | `/api/v1/projects` | ProjectCreate (application/json) | 201 |
| GET | `/api/v1/projects` | — | 200 |
| GET | `/api/v1/projects/{project_id}` | — | 200 |
| PATCH | `/api/v1/projects/{project_id}` | ProjectUpdate (application/json) | 200 |
| DELETE | `/api/v1/projects/{project_id}` | — | 204 |
| GET | `/api/v1/projects/{project_id}/artifacts/{kind}` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/artifacts/{kind}` | ArtifactWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/tasks` | TaskCreate (application/json) | 201 |
| GET | `/api/v1/projects/{project_id}/tasks` | — | 200 |
| PATCH | `/api/v1/projects/{project_id}/tasks/{task_id}` | TaskUpdate (application/json) | 200 |
| DELETE | `/api/v1/projects/{project_id}/tasks/{task_id}` | — | 204 |
| PUT | `/api/v1/projects/{project_id}/tasks/{task_id}/assignment` | TaskAssignmentWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/backlog/from-story-map` | — | 200 |
| POST | `/api/v1/projects/{project_id}/sprints` | SprintCreate (application/json) | 201 |
| GET | `/api/v1/projects/{project_id}/sprints` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/sprints/{sprint_id}` | SprintCreate (application/json) | 200 |
| PATCH | `/api/v1/projects/{project_id}/sprints/{sprint_id}/status` | SprintTransition (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/ceremonies/{kind}` | CeremonyWrite (application/json) | 201 |
| GET | `/api/v1/projects/{project_id}/ceremonies/{kind}` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/ceremonies/{kind}/{ceremony_id}` | CeremonyWrite (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/progress` | — | 200 |
| POST | `/api/v1/projects/{project_id}/coach` | CoachRequest (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/coach` | — | 200 |
| POST | `/api/v1/auth/register` | Registration (application/json) | 201 |
| POST | `/api/v1/auth/login` | Login (application/json) | 200 |
| POST | `/api/v1/auth/logout` | — | 204 |
| GET | `/api/v1/auth/me` | — | 200 |
| POST | `/api/v1/invitations/accept` | AcceptInvitation (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/leave` | — | 204 |
| POST | `/api/v1/projects/{project_id}/invitations` | InvitationCreate (application/json) | 201 |
| GET | `/api/v1/projects/{project_id}/invitations` | — | 200 |
| DELETE | `/api/v1/projects/{project_id}/invitations/{invitation_id}` | — | 204 |
| GET | `/api/v1/projects/{project_id}/members` | — | 200 |
| PATCH | `/api/v1/projects/{project_id}/members/{member_id}` | ApproveMembership (application/json) | 200 |
| DELETE | `/api/v1/projects/{project_id}/members/{member_id}` | — | 204 |
| POST | `/api/v1/projects/{project_id}/transfer-ownership` | TransferOwnership (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/lobby` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/event` | EventWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/lobby/confirm-team` | ConfirmTeam (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/membership/me` | — | 200 |
| GET | `/api/v1/projects/{project_id}/skills/me` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/skills/me` | SkillWrite (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/skills` | — | 200 |
| GET | `/api/v1/users/me/avatar` | — | 200 |
| PUT | `/api/v1/users/me/avatar` | AvatarWrite (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/case` | — | 200 |
| POST | `/api/v1/projects/{project_id}/case/manual` | ManualCase (application/json) | 201 |
| POST | `/api/v1/projects/{project_id}/case/upload` | inline (multipart/form-data) | 201 |
| GET | `/api/v1/projects/{project_id}/case/versions` | — | 200 |
| GET | `/api/v1/projects/{project_id}/case/versions/{version_id}` | — | 200 |
| GET | `/api/v1/projects/{project_id}/requirements` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/requirements/draft` | backend__api__case_models__DraftWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/requirements/approve` | ApproveRequirements (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/requirements/versions` | — | 200 |
| GET | `/api/v1/projects/{project_id}/requirements/versions/{version_id}` | — | 200 |
| POST | `/api/v1/projects/{project_id}/case/analysis` | Start (application/json) | 202 |
| GET | `/api/v1/projects/{project_id}/jobs` | — | 200 |
| GET | `/api/v1/projects/{project_id}/jobs/{job_id}` | — | 200 |
| POST | `/api/v1/projects/{project_id}/jobs/{job_id}/cancel` | — | 200 |
| GET | `/api/v1/projects/{project_id}/proposals` | — | 200 |
| GET | `/api/v1/projects/{project_id}/proposals/{proposal_id}` | — | 200 |
| POST | `/api/v1/projects/{project_id}/proposals/{proposal_id}/accept` | Accept (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/proposals/{proposal_id}/reject` | Reject (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/working-roles/feedback` | Feedback (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/launch` | — | 200 |
| GET | `/api/v1/projects/{project_id}/working-roles` | — | 200 |
| GET | `/api/v1/projects/{project_id}/working-roles/versions` | — | 200 |
| GET | `/api/v1/projects/{project_id}/working-roles/versions/{version}` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/working-roles/draft` | RolesWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/working-roles/approve` | Decision (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/working-roles/reconfirm` | Decision (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/working-roles/generate` | Start (application/json) | 202 |
| POST | `/api/v1/projects/{project_id}/working-roles/refine` | Start (application/json) | 202 |
| GET | `/api/v1/projects/{project_id}/concepts` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/concepts` | ConceptsWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/concepts/generate` | Start (application/json) | 202 |
| GET | `/api/v1/projects/{project_id}/concepts/versions` | — | 200 |
| GET | `/api/v1/projects/{project_id}/concepts/versions/{version}` | — | 200 |
| GET | `/api/v1/projects/{project_id}/concepts/{concept_id}` | — | 200 |
| POST | `/api/v1/projects/{project_id}/concepts/{concept_id}/select` | Decision (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/passport` | — | 200 |
| GET | `/api/v1/projects/{project_id}/passport/versions` | — | 200 |
| GET | `/api/v1/projects/{project_id}/passport/versions/{version}` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/passport/draft` | PassportWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/passport/approve` | Decision (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/tasks/me` | — | 200 |
| POST | `/api/v1/projects/{project_id}/plan/tasks/{task_id}/start` | ExpectedVersion (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/plan` | — | 200 |
| PUT | `/api/v1/projects/{project_id}/plan/draft` | backend__api__plan_models__DraftWrite (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/plan/generate` | Start (application/json) | 202 |
| POST | `/api/v1/projects/{project_id}/plan/validate` | ExpectedVersion (application/json) | 200 |
| POST | `/api/v1/projects/{project_id}/plan/approve` | ApprovePlan (application/json) | 200 |
| GET | `/api/v1/projects/{project_id}/plan/versions` | — | 200 |
| GET | `/api/v1/projects/{project_id}/plan/versions/{version_id}` | — | 200 |
| GET | `/api/v1/projects/{project_id}/plan/graph` | — | 200 |
| GET | `/api/v1/projects/{project_id}/plan/workload` | — | 200 |
