# УНЦ-5 — ИИ-тренер студенческих команд

Backend MVP: FastAPI, Pydantic, SQLite, Python 3.12. Проект сопровождает команду
от идеи и исследования до бэклога, спринтов, Daily, Demo и Retro.

Реализованы обе зоны Backend из `TASKS.md`: инфраструктура/API/БД и бизнес-логика.
Существующий frontend использует Vite proxy. Для работы с авторизованным backend
ему нужно подключить вход и отправку CSRF-заголовка по [контракту](docs/API.md#авторизация).

## Запуск Backend

Из корня репозитория, с установленным Python 3.12:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
cp .env.example .env
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

В уже подготовленном рабочем окружении достаточно:

```bash
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

- Swagger: [http://localhost:8000/docs](http://localhost:8000/docs).
- OpenAPI: [http://localhost:8000/openapi.json](http://localhost:8000/openapi.json).
- Проверка сервера и БД: `GET /api/v1/health`.
- Схемы материалов/встреч: `GET /api/v1/schemas`.
- [API-контракты и примеры](docs/API.md).
- [OpenAPI BE-007 Final](docs/OPENAPI_BE-007_FINAL.json) · [изменения для клиентов](docs/API_CONTRACT_BE-007_DIFF.md) · [проверки](TESTING.md).
- [Передача работы команде и ограничения](docs/BACKEND.md).

БД создаётся автоматически в `backend/database/unc5.sqlite3` и сохраняется после
перезапуска. Путь задаётся через `DATABASE_PATH`; относительные пути считаются
от текущего каталога запуска. Для локального HTTP выставьте
`AUTH_SECURE_COOKIE=false`. Для HTTPS оставьте `true` и задайте доверенные
origin через `CORS_ORIGINS`. Описание сессий и миграции: [ADR BE-001](docs/BE-001_ADR.md).

### Локальная интеграция без ключей

```bash
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_CREDENTIALS='' GIGACHAT_FREE_QUOTA_CONFIRMED=false \
  AUTH_SECURE_COOKIE=false CORS_ORIGINS=http://localhost:5173 \
  DATABASE_PATH=/private/tmp/hakai-local-integration.sqlite3 \
  .venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Доступны ручные маршруты из [действующего OpenAPI](docs/OPENAPI_BE-009.2D.json).
Для регистрации и записи отправляйте `X-Hakai-CSRF: 1`. Методы, для которых
в OpenAPI указан `Idempotency-Key`, требуют отдельный ключ на каждую команду.
Запросы после входа используют сессионную cookie.

Воспроизводимый офлайн-сценарий от регистрации до проверенного результата
использует синтетический провайдер и отдельную временную БД:

```bash
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_CREDENTIALS='' GIGACHAT_FREE_QUOTA_CONFIRMED=false \
  .venv/bin/python -m pytest -q tests/test_backend_completion_flow.py
```

[Текущее состояние интеграции](BACKEND_COMPLETION_STATUS.md) ·
[проект контракта BE-009.2E](docs/API_CONTRACT_BE-009.2E_PROPOSAL.md).

## Подключение ИИ

Ручной сценарий работает без ключей. Для Hako используется GigaChat.
Рагим проверяет условия доступной квоты и задаёт настройки в локальном `.env`.

```dotenv
GIGACHAT_CREDENTIALS=
GIGACHAT_SCOPE=GIGACHAT_API_PERS
GIGACHAT_MODEL=GigaChat-4 708B-A41B
GIGACHAT_FREE_QUOTA_CONFIRMED=false
HAKO_ENABLED=false
AI_TIMEOUT_SECONDS=45
```

После подтверждения квоты задайте локальные учётные данные, включите
`GIGACHAT_FREE_QUOTA_CONFIRMED` и `HAKO_ENABLED`, затем запустите
`python -m backend.services.hako_worker` с той же базой, что у API.
`GIGACHAT_MODEL` выбирает модель. `AI_DISABLED=true` отключает Hako
и оставляет ручное планирование доступным. Синхронный `POST /coach`
отключён независимо от настроек. Старая история доступна через
`GET /coach`. `.env` и БД исключены из Git.

Hako хранит предложения отдельно. Тимлид переносит выбранное предложение
в черновик, проверяет его и утверждает отдельным запросом. Сценарий
планирования и управление задачами описаны в [API-контракте](docs/API.md#рабочий-план-hakai).
Автоматические проверки используют fake-провайдер.

## Проверки

```bash
python -m pip install -r backend/requirements-dev.txt
python -m pytest -q
ruff check backend tests
ruff format --check backend tests
```

Тесты создают отдельные временные SQLite-файлы. Покрыты ручной цикл всех этапов,
перезапуск, связи данных, состояния спринтов, конкурентное сохранение материалов,
CORS, AI-контекст, ошибки провайдера и запрет автоматического применения черновиков.

## Документы проекта

Действует [ТЗ 2.3.1](docs/SPECIFICATION.md) и Feature Freeze.
[ТЗ 2.3](docs/SPECIFICATION_2.3.md), [ТЗ 2.2](docs/SPECIFICATION_2.2.md) и [ТЗ 2.1.1](docs/SPECIFICATION_2.1.1.md) сохранены для истории.
[Правила поведения Hako](docs/AI_BEHAVIOR.md) · [архитектура ядра](docs/HAKO_CORE_ARCHITECTURE.md) ·
[план BE-009](docs/BE-009_IMPLEMENTATION_PLAN.md) · [состояние backend](docs/BACKEND_STATE.md).
[Итог BE-006B](docs/BE-006B_REPORT.md) и
[изменения для frontend и AI](docs/API_CONTRACT_BE-006B_DIFF.md).

- [Правила разработки](AGENTS.md).
- [Архитектура](ARCHITECTURE.md) — файл находится в корне, хотя старые документы
  ссылаются на планируемый путь `docs/ARCHITECTURE.md`.
- [Требования MVP](docs/MVP.md).
- [Обязанности участников](TASKS.md).

Авторизация и разграничение доступа относятся к P2 исходного MVP. Эта реализация
предназначена для локальной командной демонстрации; запуск по умолчанию слушает loopback.
