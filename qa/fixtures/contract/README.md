# Contract fixtures — копия из пакета сдачи

Источник: `HAKAI_ANDRE_FINAL_HANDOFF_20261212/common/contract/` (11.12.2026).
Скопировано без изменений для воспроизводимости QA вне распакованного пакета.

| Файл | Назначение |
|---|---|
| `operations.json` | 32 предложенные logical operations (НЕ HTTP endpoints) |
| `scenarios.json` | 25 синтетических UI-состояний для проверки отображения |
| `baseline_fixtures.json` | 18 canned-маршрутов для локального mock-сервера |
| `provider_vectors.json` | 12 семантических векторов transport seam |

Правила использования:

- это `DEMO / synthetic`, не настоящие проектные данные;
- `fixture_server.py` не воспроизводит авторизацию, CSRF, ACL и атомарность,
  поэтому результат проверки на fixtures — `FIXTURE`, а не `PASS` продукта;
- в production эти файлы и mock-маршруты не переносятся;
- машинный baseline API остаётся `docs/OPENAPI_BE-009.2D.json`.
