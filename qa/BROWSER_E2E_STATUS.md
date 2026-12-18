# BROWSER_E2E_STATUS — статус браузерных проверок

Дата: 18.12.2026. База: `main` @ `c24f844`. Итог: **BLOCKED**.
Полный продуктовый E2E в браузере не выполнен. Причина подтверждена
свежим экспериментом, а не предположением.

## Что запускалось

```bash
AI_DISABLED=true HAKO_ENABLED=false GIGACHAT_FREE_QUOTA_CONFIRMED=false \
GIGACHAT_CREDENTIALS='' .venv/bin/python qa/harness/browser_e2e.py
```

Скрипт сам поднимает:

- backend: `uvicorn backend.main:app` на `127.0.0.1:8000`, временная SQLite,
  `AI_DISABLED=true`, `HAKO_ENABLED=false`, `AUTH_SECURE_COOKIE=false`;
- frontend: `npm run dev` (Vite) на `127.0.0.1:5173`;
- Chromium (Playwright) с записью console, сетевых ответов и скриншотов.

Логи: `qa/TEST_RESULTS/05_browser_e2e.log`, `.meta.txt`.
Сырые данные: `qa/evidence/browser/E2E_RESULT.json` (`product_base` =
`c24f844114cc47d0488d373e950fe3fa1d0d8f0f`, `status=BLOCKED`).

## Наблюдения

| # | Проверка | Результат | Доказательство |
|---|---|---|---|
| 1 | Landing открывается | PASS | `01_landing.png` |
| 2 | Без сессии UI показывает «Войдите в аккаунт», экрана входа нет | PASS | GET `/api/v1/projects` → 401; `02_projects_unauth.png` |
| 3 | После регистрации (выполнена из страницы) cookie `hakai_session` принимается: список проектов → 200 | PASS | `03_projects_authenticated.png` |
| 4 | Создание проекта через UI → `POST /api/v1/projects` → **403 `csrf_rejected`** | PASS | `04_create_csrf_error.png`; alert «Запрос не прошёл проверку CSRF.» |
| 5 | Тот же запрос из страницы с `X-Hakai-CSRF: 1` → **201** | PASS | `E2E_RESULT.json` → `api_calls` |
| 6 | `prefers-reduced-motion: reduce` отключает transition/animation | PASS | `E2E_RESULT.json` → `reduced_motion_static` |
| 7 | Landing на 390×844 без горизонтального overflow | PASS | `05_mobile_landing.png`; `E2E_RESULT.json` → `mobile_landing_no_overflow` |

Ключевой вывод не изменился: backend и сессия работают, но frontend не
отправляет `X-Hakai-CSRF` (`frontend/src/service.ts`) и не имеет экрана
входа. Любая запись из UI обречена на 403 (D-002). Карта мира, Kanban и
прогресс P0 в UI отсутствуют (D-003).

## Почему это BLOCKED, а не FAIL продукта

Сценарий Q30 «полный путь после merge» требует UI для входа, проекта, лобби,
плана, задач и мира. В baseline такого UI нет: frontend остаётся демо
SprintMind (`backlog`, `coach`, `artifacts`), маршруты `/projects`, `/lobby`,
`/plan`, `/threads`, `/snapshot` в нём не используются. Поэтому браузерный
E2E не может стартовать, а подтверждённый 403 записи — известный дефект D-002,
а не случайная ошибка стенда.

## Что не проверено (NOT RUN)

- полный путь: регистрация → проект → приглашения → лобби → кейс → план →
  задача → отчёт → проверка → Kanban/мир;
- роли и ACL в браузере (гость, участник, ментор, тимлид);
- world/Kanban UI, карта PDLC, прогресс, анимации;
- внутренние экраны на мобильной вёрстке и доступность с клавиатуры;
- реальные ответы Hako в браузере (провайдер не допущен).

## Что нужно, чтобы разблокировать

1. Экран входа/регистрации и обработка 401 в UI.
2. Заголовок `X-Hakai-CSRF: 1` для всех небезопасных запросов в
   `frontend/src/service.ts`.
3. UI для проекта, лобби, плана, задач и мира/Kanban на маршрутах текущего API.
4. Загрузка плана, задач и прогресса с сервера (UX-11).
5. Отдельный прогон `browser_e2e.py` после этих изменений; только тогда
   статус может стать PASS, а не PARTIAL.

## Ограничения доказательства

- Регистрация для проверки №3 выполнена из самой страницы через `fetch`,
  потому что экрана входа нет. Это обход отсутствующего UI, а не
  подтверждение пользовательского сценария.
- Скриншоты сделаны в headless Chromium, viewport 1440×960; мобильный —
  390×844.
- Секреты и реальные данные не использовались; БД временная и удалена.
