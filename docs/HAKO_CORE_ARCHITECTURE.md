# Hako Core — архитектурный проект BE-009.0

Статус: предлагаемая архитектура, не схема реализованного кода. База: BE-008 Final report, ARCHITECTURE.md, API.md и OPENAPI_BE-008_FINAL.json. Исходники не проверены. Сохранять модульный монолит Python 3.12/FastAPI/Pydantic/SQLite, существующий worker и транспортный интерфейс. Не вводить Redis, Celery, векторную БД, внешние агенты или микросервисы ради названий. Рагим отвечает за транспорт GigaChat; интеллектуальные политики — Denis.

## Границы и поток
Frontend → API/session/CSRF/ACL → deterministic intent/action router → context builder → policy + prompt registry → persistent job/usage reservation → provider GigaChat → schema/reference/policy validator → transactional publish → events/read models. Прямые действия, известные серверу (срок, фокус, snooze, выбор ответа), не требуют модели. Для неоднозначного естественного вопроса не делать отдельный классификационный вызов. Вызов только после проверки кэша и budget, без write-lock на сети. Результат с предложениями ≠ исполнение. Использовать существующие `ai_jobs`, `ai_job_requests`, `ai_proposals`, `ai_usage`, worker lease/token, версионирование и транзакционный sync. Старые шесть операций сохранить совместимыми; новые операции добавлять по этапам, не ломать их контракты.

## Логические контракты (названия условные)
| Узел | Вход | Выход и инвариант |
|---|---|---|
| Orchestrator | actor, project, operation, task/thread, request key | проверенный scope и путь deterministic/cached/job; никаких произвольных команд |
| Context Builder | scope, intent, current revision vector | разрешённый immutable context, provenance, отсутствующие источники; no private cross-scope |
| Policy | operation, rules, regulation, urgency, help scope | разрешённые предложения, необходимые подтверждения |
| Prompt Registry | operation, version, context | bounded composed instructions, schema version, fingerprint |
| Budget | priority, actor/project, estimated use, reserve | атомарная квитанция до каждого вызова; unknown outcome separate |
| Provider | validated input, supported model | response/error/usage when available, no DB writes; redacted logs |
| Validator | result, source refs, schema, current rights/versions | safe message/proposals or error; checks before apply again |
| Memory | typed observation/proposal + consent | private durable fact or unchanged; never canonical project overwrite |
| Packages | authorized scope + purpose/tool + sources | manifest, versioned artifacts, stale reason; no external execution |
| Coordination | events, threads, risk state | targeted question/notification/proposal; not automatic approvals |

## Persistence and authorization
Extend current schema after source inspection; logical models are not table names. Thread has project, kind (team/private/group), owner/members, lifecycle version and scope epoch; message has actual server author, sequence/time, body bounded, task ref optional, source refs, reply/AI job ref, idempotency. Private thread is one per member/project (cross-project profile separated); task context is filter not new thread. Group membership revision controls history/read/reopen/download; never infer permission from title or project role alone. Pending question records recipient, topic/safe options, source version, status and answer/snooze separately. Group states active/waiting/archived (proposal-to-close an independent pending question); linked issue and task statuses separate. Explicit create/close/reopen rights validated atomically. R-03 requires two explicit consents for creation and reopening, unanimous current membership for closure, and a moderation hold after forced removal. Reopening retains only authorized archival slices and issues fresh admission periods where required. Derived outputs require an intersection of verified sources for every recipient. Any mode without an active teamlead in storage requires separate R-01 authorization.

Memory records scope/owner, category, claim, provenance, confidence *class* not numeric truth, version, consent state/time, supersession; project truth resolved from canonical tables. Diagnostics reuse blocker IDs, record hypothesis/attempt/result/limitations, shared/private scope separate. Package manifest contains purpose, source IDs/versions, authorization fingerprint, tool/mode, generation version, file paths/sizes/hash, stale status and supersession; download rechecks authorization. ZIP bounded safe paths, no traversal/symlinks, no secrets, binary untrusted attachment not sent automatically; limits reuse or explicitly set after measurement. Never fetch supplied URL. Use allowed text extraction with existing safety limits, do not add arbitrary executors.

## Sync, races and migrations
Reuse BE008 precommit publisher, signed cursors, scope epochs, bounded event feeds and personal notifications. Group events should be filtered by thread ACL, no common-channel leak of private actor/object/version even via aggregate changes; choose personal invalidation or new scoped stream after inspection. Role/access revoked mid-job: invalidate before publishing/reading. Recheck source version vector after network and at apply; stale result cannot silently update current memory. Idempotency + expected version on transitions, rollback publication on failure; avoid holding read/write transaction during model calls. Migration backfill only real data, preserve old BLOBs, keys, API and historical attribution. Test concurrency and two-client revocation, CAS, idempotency, stale cache, restore. No schema changes in BE009.0.

## Budget
Keep existing safety switches and conservative defaults until verified: BE005 report documents HAKO_ENABLED=false, AI_DISABLED=true, local 20/day UTC, queue 50 (not provider quota). No real calls until credential incident resolved and owner approves. Atomic reservation per attempt, known usage vs unknown separate, existing ambiguous post-reservation expiry no automatic retry. Priority by urgency and fairness; aging cannot override hard cap or protected reserve. Maintain global cap then project/member soft distribution; release unused soft capacity only within hard cap. Defense reserve configurable by deadline and format; no fixed ratio, no defense reserve for no-defense project. Policy for critical reserve override auditable; numerical parameters require measurement. Cache identity includes operation, purpose, exact scope/rights epoch, relevant revision vector, model, prompt/schema version, tool and depth; no cross-user private reuse. Default no unnecessary model calls in timer loop. Store redacted technical metadata only; never expose quota in participant DTO, notifications, logs accessible to users or UI.

## Degradation
Provider disabled/exhausted/failure: no fake answer, keep user input/history, allow deterministic features and manual path. Distinguish queued/running/failed/stale/canceled/succeeded in API after design; no fabricated answer. Retry only known safe failure, bounded; one repair P0 if valid reservation; optional one critique for substantial risk. Critical warning server-driven even without model. Recovery of worker not equivalent to delivery of external notification.

## Frontend boundary
One personal chat with task context, team chat + group chats, pending question projection; no client-supplied author/role. Server provides event-backed avatar state and urgency signal, UI doesn't calculate progress or use LLM. Mini-dialog opens nonmodal, free input primary; navigation shares history. Render safe text, actions from allowlisted IDs, never arbitrary model HTML/commands. Contracts must be reviewed before coding; actual OpenAPI is preserved until implementation. Frontend/browser/GigaChat not validated here.


## Реализованный контур BE-009.2C

Общий worker и SQLite-очередь исполняют `conversation` с серверным
офлайн-адаптером, который получает неизменяемые сообщения system/user.
`chat_answer_jobs` связывает задание, инициатора, чат и сообщения.
Контекст включает текущий текст, до 12 предыдущих сообщений из того же
чата после границы допуска и название с версией утверждённого плана для
задачи личного чата. Хеш проекции и метки авторизации перепроверяются
перед каждой отправкой и перед записью. Ответ с серверным авторством Hako,
состояние задания и событие чата коммитятся вместе. Внешний адаптер
отклоняет `conversation` до вызова транспорта.
[Отчёт BE-009.2C](BE-009.2C_REPORT.md).


## Реализованный контур BE-009.2D

`conversation-2` принимает одно необязательное предложение памяти.
Worker связывает его только с текущим собственным сообщением в личном
чате. SQLite v17 хранит версии содержания и квитанции действий владельца.
Активные согласия отбираются по разрешённому источнику и словарной
релевантности. Версии отобранных записей участвуют в повторной проверке
проекции. История сохраняет ссылки на прямые и унаследованные
основания ответа. После отзыва эти ответы исключаются из будущего
контекста. Командный контекст личную память не получает.
[Отчёт BE-009.2D](BE-009.2D_REPORT.md).
