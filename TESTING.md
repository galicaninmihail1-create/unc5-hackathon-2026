# Проверки backend hakai.

## Офлайн-тесты

Используйте Python 3.12 и установленные зависимости разработки.
Фикстуры pytest создают временную SQLite. Тестовый worker получает
fake provider. Для изолированного приёмочного прогона отключите
загрузку dotenv и исходящие соединения внутри pytest.

```bash
env -i PATH=/usr/bin:/bin PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 AI_DISABLED=true .venv/bin/python - <<'PYTEST'
import socket

import dotenv
import pytest


def deny_connections(*_args, **_kwargs):
    raise AssertionError("Outbound network blocked for audit")


dotenv.load_dotenv = lambda *_args, **_kwargs: False
socket.socket.connect = deny_connections
socket.socket.connect_ex = deny_connections
socket.create_connection = deny_connections
raise SystemExit(pytest.main(["-q"]))
PYTEST
```

## HTTP-приёмка BE-007

Запустите из корня репозитория в отдельной временной директории.

```bash
env -i PATH=/usr/bin:/bin PYTHONPATH=. .venv/bin/python tests/smoke_be007.py --out /tmp/hakai-be007-acceptance
```

Сценарий использует HTTP на loopback, отдельную SQLite на прогон и
действующие cookies двух пользователей для командных сценариев.
Запускаются три сценария — командный с fake worker, командный без
Hako и ручной соло. Тестовые producer и consumer обмениваются
значением по HTTP. После смены интерфейса проверяются 404
для старого пути и успех нового. Сохраняются логи компонентов,
логи Uvicorn, БД и OpenAPI работающего сервера. Для нового
прогона укажите новую директорию.

Машинная схема и результаты проверок доступны в [контракте](docs/API_CONTRACT_BE-007_DIFF.md)
и [отчёте](docs/BE-007_REPORT.md). Реальная клиентская интеграция
и браузерная проверка требуют согласованных версий frontend и AI.


## HTTP-приёмка BE-008.1

```bash
env -i PATH=/usr/bin:/bin PYTHONPATH=. .venv/bin/python tests/smoke_be007.py --work-state --out /tmp/hakai-be008-acceptance
```

Используйте новую временную директорию. Флаг добавляет чтения
`/work-state` в три сценария и проверяет совпадение с деталью задачи,
права двух cookie-сессий, расчёты до и после человеческого решения,
устаревание контракта, выбор фокуса и восстановление после перезапуска.
Сохраняются NDJSON по этапам, OpenAPI работающего сервера и исходные
SQLite. Отдельный локальный замер использует 100 задач, 99 зависимостей,
один прогрев и 20 последовательных запросов на loopback.


## HTTP-приёмка BE-008.2

```bash
env -i PATH=/usr/bin:/bin PYTHONPATH=. .venv/bin/python tests/smoke_be0082.py --out /tmp/hakai-be0082-acceptance
```

Укажите новую временную директорию. Прогон поднимает локальный Uvicorn,
реальные loopback-компоненты и независимые cookie-сессии. В режиме с
fake worker настоящий провайдер не вызывается. Сохраняются временные
SQLite, логи, фактический OpenAPI и `measurement.json` по 20 изменениям.
Замер включает интервал polling и применение снимка вторым клиентом.


## HTTP-приёмка BE-008 Final

```bash
env -i PATH=/usr/bin:/bin PYTHONPATH=. .venv/bin/python tests/smoke_be0082.py --out /tmp/hakai-be008-final-http
env -i PATH=/usr/bin:/bin PYTHONPATH=. .venv/bin/python tests/smoke_be008_final.py --out /tmp/hakai-be008-final-large
```

Команды запускают локальные Uvicorn в новых временных каталогах. Первый
прогон сохраняет OpenAPI и измеряет 20 обновлений второго клиента с
разной фазой относительно двухсекундного polling. Второй строит план
из 100 задач и 99 зависимостей, измеряет чтения и записи, отдельно
записывает длительность от получения SQLite write lock до commit и
проверяет атомарное подтверждение и адресное устаревание. Рабочие
пользовательские базы и реальный провайдер не используются.

## BE-009.1 Final

Для быстрой проверки запустите `pytest -q tests/test_hako_core.py tests/test_hako_public.py tests/test_hako_dispatch.py`
в офлайн-окружении. Полный `pytest -q` выполняется с блокировкой IP-соединений
и DNS, отключённым чтением `.env` и временной SQLite. Тесты используют fake
или подменённый SDK. Отдельно фиксируются серверный E2E, неподтверждённая
внешняя отправка, браузер и качество ответов. [Результаты](docs/BE-009.1_FINAL_REPORT.md).

## BE-009.2B

Запустите `pytest -q tests/test_conversations.py` под офлайн-запускателем
с отключённым dotenv и IP-соединениями на временных базах. Тесты проходят
реальный HTTP, отдельно проверяют сериализацию при уходе участника,
повтор с другого устройства, приватные курсоры и откат публикации.
При проверке миграции v14 → v15 сравнивайте существующие данные, BLOB
и события. Выполняйте `PRAGMA quick_check` и `PRAGMA foreign_key_check`
для тестовых баз. Действующий `/openapi.json` должен совпасть с
[артефактом](docs/OPENAPI_BE-009.2B.json). [Результаты](docs/BE-009.2B_REPORT.md).
