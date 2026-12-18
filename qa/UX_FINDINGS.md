# UX_FINDINGS — наблюдения по интерфейсу (задача Q05)

Дата: 18.12.2026. База: `main` @ `c24f844`. Ветка: `develop_local` (основной каталог репозитория).
Это проверка **смысла и UX**, а не backend-аудит. Frontend и backend не
изменялись: всё найденное оформлено наблюдениями и карточками в
`qa/DEFECTS.csv`.

Внимание: в `qa/PRODUCT_ACCEPTANCE.csv` ID `Q05` — это кейс голосования R-01.
Здесь `Q05` — ID задачи QA (UX: severity, квоты, язык новичка, mini, motion,
world=Kanban, stale/error/loading, отсутствие фиктивного прогресса).

## 1. Как проверялось

| Источник | Что даёт | Ограничение |
|---|---|---|
| `frontend/src/*.tsx`, `*.ts`, `styles.css` | фактическая разметка, роли, тексты, CSS | статический анализ |
| `qa/evidence/browser/*.png` + `E2E_RESULT.json` | реальный Chromium, Vite, uvicorn на `c24f844` | 1440×960 и 390×844, только landing/проекты/ошибка CSRF |
| `qa/evidence/SMOKE_LIVE.json` | живые 401/403, AI disabled, ручной режим на `c24f844` | без визуальной оценки |
| `qa/TEST_RESULTS/06_backend_delivery_retest.log` | backend HTTP-маршруты для мини-диалогов, ментора, групп и т.д. | UI к этим маршрутам не подключён |
| `qa/harness/test_contract_shapes.py` | в ответах нет `usage`/`quota`/секретов | контракт, не провайдер |

Скриншоты: `01_landing.png`, `02_projects_unauth.png`,
`03_projects_authenticated.png`, `04_create_csrf_error.png`,
`05_mobile_landing.png`.
Лог прогона: `qa/TEST_RESULTS/05_browser_e2e.log`.

## 2. Наблюдения

| ID | Область | Фактическое поведение | Статус | Доказательство |
|---|---|---|---|---|
| UX-01 | Loading / error / retry | Загрузка показывает `role="status"` «Загружаем рабочее пространство…»; ошибка — `role="alert"` и кнопка «Повторить попытку». В браузере без сессии виден alert и кнопка повтора | PASS | `frontend/src/main.tsx`; `02_projects_unauth.png` |
| UX-02 | Reduced motion | `@media (prefers-reduced-motion: reduce)` отключает animation/transition/scroll-behavior; в Chromium с `reduced_motion=reduce` computed transition — `0s`, animation — `none` | PASS | `frontend/src/styles.css`; `E2E_RESULT.json#reduced_motion_static` |
| UX-03 | Отсутствие фиктивного прогресса | Прогресс считается только из реальных задач (`completion()`); при нуле задач показывается «—»/пустое состояние, таймеров и «фейковых» процентов нет. При AI disabled API отдаёт `ai_unavailable`, а не выдуманный ответ | PARTIAL | `frontend/src/model.ts`; `frontend/src/ui.tsx`; `SMOKE_LIVE.json#critical_review_reports_unavailable`; UI-путь Hako в браузере не прогонялся |
| UX-04 | Четыре severity | В CSS есть `positive`/`warning`/`danger`, но в разметке используется практически только `.alert` (danger). Отдельных информационного, предупреждающего и блокирующего состояний с разным текстом/иконкой/ролью нет | PARTIAL | `frontend/src/styles.css`; `frontend/src/main.tsx` |
| UX-05 | Скрытые квоты | В проверенных ответах и fixtures нет `usage`, `quota`, `tokens_left`, `cost`; UI не показывает внутренние лимиты | PASS (contract) | `qa/evidence/FIXTURE_COVERAGE.csv`; `qa/harness/test_contract_shapes.py`; `qa/TEST_RESULTS/03_contract_fixtures.log` |
| UX-06 | Язык новичка | Весь видимый текст на русском, без англицизмов в основных действиях; подсказки описывают следующий шаг. Адаптации под уровень (новичок/опытный) и реальных ответов Hako нет | PARTIAL | `frontend/src/model.ts`; `frontend/src/navigation.ts`; реальный Hako не допущен |
| UX-07 | Nonmodal mini-диалог | Backend HTTP `/mini-dialogues` и `/discussions` реализован и покрыт тестами, но панели/сворачивания/личной истории в UI нет | BLOCKED (UI) | `qa/evidence/CAPABILITY_MAP.csv` (Q18); `qa/DEFECTS.csv` D-003 |
| UX-08 | world = Kanban | Карты мира, Kanban и визуального прогресса P0 нет. Есть демо-разделы SprintMind (`backlog`, `progress`), но они не про мир Hako | BLOCKED | `qa/DEFECTS.csv` D-003; `qa/evidence/CAPABILITY_MAP.csv` (Q03, Q25) |
| UX-09 | Stale / конфликт версий | На 409 UI выбрасывает понятное сообщение «Конфликт версий. Ваши правки не сохранены…» и предлагает обновить страницу; повторного применения старых данных нет | PARTIAL | `frontend/src/service.ts`; в браузере конфликт не воспроизводился |
| UX-10 | Мобильная вёрстка и клавиатура | Landing на 390×844 без горизонтального overflow; есть media queries 760/480 px, skip-link, `aria-label`, `focus-visible`, закрытие меню по Escape. Внутренние экраны и axe-прогон не проверялись | PARTIAL | `frontend/src/styles.css`; `frontend/src/main.tsx`; `05_mobile_landing.png`; `E2E_RESULT.json#mobile_landing_no_overflow` |
| UX-11 | Данные проекта в UI | `loadProject()` загружает только `idea`, `canvas` и историю наставника; `plan`, `research`, `goals`, задачи и спринты в UI всегда пустые. «Готовность материалов» и «Прогресс» считаются по пустым локальным данным и могут показывать 0 %, хотя на сервере план уже есть | PARTIAL | `frontend/src/service.ts`; `frontend/src/navigation.ts` |
| UX-12 | Ошибка записи из UI | Любое создание/сохранение из UI получает 403 `csrf_rejected`: frontend не отправляет `X-Hakai-CSRF`. Пользователь видит alert, но не понимает, что делать | FAIL | `04_create_csrf_error.png`; `E2E_RESULT.json#ui_create_without_csrf`; `frontend/src/service.ts`; `qa/DEFECTS.csv` D-002 |

## 3. Что это значит для приёмки

- Базовый каркас интерфейса (загрузка, ошибка, повтор, конфликт, reduced
  motion, доступность с клавиатуры) выглядит продуманным, но подтверждён
  в основном статически.
- Backend на `c24f844` существенно расширен (гости, governance, ментор,
  группы/споры/мини-диалоги, пакеты, данные, защита), однако продуктовый UI
  Hako к этим маршрутам не подключён. Поэтому UX-приёмка Q05 не может быть
  PASS: подтверждены только отдельные состояния оболочки.
- Критичный барьер — не косметика, а D-002: без auth-экрана и CSRF-заголовка
  пользователь не может создать проект из UI. Это блокирует и Q30.

## 4. Что проверить после подключения UI

1. Вход/регистрация и обработка 401 в UI; после логина — реальный список
   проектов, а не «Войдите в аккаунт».
2. `X-Hakai-CSRF: 1` на всех POST/PUT/PATCH/DELETE в `service.ts`.
3. Загрузка плана, задач, спринтов и прогресса с сервера; отсутствие
   0 % при непустом плане.
4. Четыре уровня сообщений: информация, предупреждение, ошибка, блокер —
   с разными `role`/текстом и без скрытых квот.
5. `prefers-reduced-motion` с реальной эмуляцией; мобильный viewport;
   keyboard-only проход; axe или аналог.
6. mini-диалог: сворачивание не равно согласию, история личная, свободный
   текстовый ответ.
7. world = Kanban: одна и та же задача в мире и в Kanban, без двух
   расходящихся источников правды.

## 5. Ограничения

- Оценки языка и «понятности» статические; реальные ответы Hako не
  проверялись (AUD-001 / F-05 / R-06).
- Браузерный прогон — это эксперимент вокруг блокера, а не полный E2E.
  Подробности и статус: `qa/BROWSER_E2E_STATUS.md`.
- Новые дефекты сверх `DEFECTS.csv` не заводились, чтобы не расширять scope
  в Feature Freeze; UX-07/UX-08/UX-11/UX-12 покрыты D-002/D-003.
