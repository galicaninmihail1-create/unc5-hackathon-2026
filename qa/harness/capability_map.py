"""WP1: карта возможностей по 30 стартовым кейсам (перепроверка 18.12.2026).

Скрипт статически сверяет шаги кейсов с живым OpenAPI `backend.main:app`
и с logical-контрактом из fixtures. Он не запускает продукт и не доказывает
PASS: результат — только классификация ACTUAL / PARTIAL / LOGICAL_ONLY /
ABSENT / NOT_RUN с точным списком отсутствующих маршрутов.

Запуск (из корня репозитория):
    .venv/bin/python qa/harness/capability_map.py
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
OPERATIONS_PATH = ROOT / "qa/fixtures/contract/operations.json"
OPENAPI_SOURCE = "backend.main:app.openapi() @ c24f844"
OUTPUT_CSV = ROOT / "qa/evidence/CAPABILITY_MAP.csv"
OUTPUT_SUMMARY = ROOT / "qa/evidence/CAPABILITY_MAP_SUMMARY.txt"

AUTH_READ = "session; project role checked on server (not re-audited)"
AUTH_WRITE = "session + X-Hakai-CSRF: 1; project role checked on server (not re-audited)"

# Шаги кейсов: либо реальные HTTP-пары (method, path), либо logical operations,
# либо явно отсутствующая возможность. Paths указаны без префикса /api/v1.
CASES: list[dict] = [
    {
        "id": "Q01",
        "priority": "P0-A",
        "title": "Две независимые сессии, приглашение и лобби",
        "steps": [
            {
                "name": "register/login/me",
                "http": [("post", "/auth/register"), ("post", "/auth/login"), ("get", "/auth/me")],
            },
            {
                "name": "project + invite",
                "http": [("post", "/projects"), ("post", "/projects/{project_id}/invitations")],
            },
            {"name": "accept invitation", "http": [("post", "/invitations/accept")]},
            {
                "name": "lobby",
                "http": [
                    ("get", "/projects/{project_id}/lobby"),
                    ("post", "/projects/{project_id}/lobby/confirm-team"),
                ],
            },
            {
                "name": "snapshot both sessions",
                "http": [("get", "/projects/{project_id}/snapshot")],
            },
        ],
    },
    {
        "id": "Q02",
        "priority": "P0-A",
        "title": "Кейс → требования → роли → концепция → паспорт → план",
        "steps": [
            {
                "name": "case",
                "http": [
                    ("post", "/projects/{project_id}/case/manual"),
                    ("post", "/projects/{project_id}/case/analysis"),
                ],
            },
            {
                "name": "requirements",
                "http": [
                    ("put", "/projects/{project_id}/requirements/draft"),
                    ("post", "/projects/{project_id}/requirements/approve"),
                    ("get", "/projects/{project_id}/requirements/{requirement_id}/confirmations"),
                ],
            },
            {
                "name": "working roles",
                "http": [
                    ("put", "/projects/{project_id}/working-roles/draft"),
                    ("post", "/projects/{project_id}/working-roles/approve"),
                ],
            },
            {
                "name": "concept",
                "http": [
                    ("post", "/projects/{project_id}/concepts/generate"),
                    ("post", "/projects/{project_id}/concepts/{concept_id}/select"),
                ],
            },
            {
                "name": "passport",
                "http": [
                    ("put", "/projects/{project_id}/passport/draft"),
                    ("post", "/projects/{project_id}/passport/approve"),
                ],
            },
            {
                "name": "plan",
                "http": [
                    ("post", "/projects/{project_id}/plan/generate"),
                    ("post", "/projects/{project_id}/plan/approve"),
                ],
            },
        ],
    },
    {
        "id": "Q03",
        "priority": "P0-A",
        "title": "Задача, evidence, отчёт, review, human approve",
        "steps": [
            {
                "name": "task start",
                "http": [("post", "/projects/{project_id}/plan/tasks/{task_id}/start")],
            },
            {
                "name": "result revision",
                "http": [("post", "/projects/{project_id}/plan/tasks/{task_id}/results")],
            },
            {
                "name": "evidence",
                "http": [("post", "/projects/{project_id}/results/{revision_id}/evidence")],
            },
            {
                "name": "review",
                "http": [("post", "/projects/{project_id}/results/{revision_id}/reviews")],
            },
            {
                "name": "critical review",
                "http": [
                    ("post", "/projects/{project_id}/results/{revision_id}/critical-review"),
                    (
                        "post",
                        "/projects/{project_id}/results/{revision_id}/critical-review/decisions",
                    ),
                ],
            },
            {
                "name": "world/Kanban state",
                "http": [
                    ("get", "/projects/{project_id}/work-state"),
                    ("get", "/projects/{project_id}/snapshot"),
                ],
            },
            {
                "name": "external report import",
                "absent": (
                    "отдельный маршрут импорта внешнего отчёта не опубликован; "
                    "есть только revision результата"
                ),
            },
        ],
    },
    {
        "id": "Q04",
        "priority": "P0-A",
        "title": "Hako fake, unavailable и ручной путь",
        "steps": [
            {
                "name": "threads/messages",
                "http": [
                    ("get", "/projects/{project_id}/threads"),
                    ("post", "/projects/{project_id}/threads/{thread_id}/messages"),
                ],
            },
            {
                "name": "answer job",
                "http": [
                    (
                        "post",
                        "/projects/{project_id}/threads/{thread_id}/messages/{message_id}/answer",
                    ),
                    ("get", "/projects/{project_id}/jobs/{job_id}"),
                    ("post", "/projects/{project_id}/jobs/{job_id}/cancel"),
                ],
            },
            {
                "name": "manual continue",
                "http": [("post", "/projects/{project_id}/plan/tasks/{task_id}/start")],
            },
            {
                "name": "novice UI / fake progress",
                "absent": (
                    "нового UI Hako в baseline нет; проверка отображения только MANUAL/NOT RUN"
                ),
            },
        ],
    },
    {
        "id": "Q05",
        "priority": "P0-B",
        "title": "Голосование R-01: 3 за 1 против, затем 4 за",
        "steps": [
            {"name": "propose/vote", "logical": ["governance.propose", "governance.vote"]},
            {"name": "deadline finalization", "logical": ["governance.vote"]},
        ],
    },
    {
        "id": "Q06",
        "priority": "P0-B",
        "title": "Owner не утверждает план единолично",
        "steps": [
            {"name": "read governance mode", "logical": ["governance.read"]},
        ],
    },
    {
        "id": "Q07",
        "priority": "P0-B",
        "title": "Смена состава инвалидирует старое голосование",
        "steps": [
            {
                "name": "vote and version change",
                "logical": ["governance.propose", "governance.vote"],
            },
        ],
    },
    {
        "id": "Q08",
        "priority": "P0-B",
        "title": "Делегирование ментору и отзыв",
        "steps": [
            {"name": "delegate/revoke", "logical": ["governance.delegate"]},
        ],
    },
    {
        "id": "Q09",
        "priority": "P0-A/B",
        "title": "Task mentor: только назначенная область",
        "steps": [
            {"name": "mentor summary", "logical": ["mentor.summary"]},
        ],
    },
    {
        "id": "Q10",
        "priority": "P0-A/B",
        "title": "Team mentor: сводка без private/group",
        "steps": [
            {"name": "mentor summary", "logical": ["mentor.summary"]},
        ],
    },
    {
        "id": "Q11",
        "priority": "P0-B",
        "title": "Группа по двум согласиям, TL не вето",
        "steps": [
            {"name": "propose/consent", "logical": ["group.propose", "group.consent"]},
        ],
    },
    {
        "id": "Q12",
        "priority": "P0-B",
        "title": "Новый допуск, старая история недоступна",
        "steps": [
            {"name": "membership/detail", "logical": ["group.membership", "group.detail"]},
        ],
    },
    {
        "id": "Q13",
        "priority": "P0-B",
        "title": "Закрытие группы единогласно",
        "steps": [
            {"name": "close", "logical": ["group.close_propose", "group.close_vote"]},
        ],
    },
    {
        "id": "Q14",
        "priority": "P0-B",
        "title": "Исключение при closing и hold",
        "steps": [
            {"name": "membership/hold", "logical": ["group.membership", "dispute.read"]},
        ],
    },
    {
        "id": "Q15",
        "priority": "P0-B",
        "title": "Независимый арбитр и вердикт",
        "steps": [
            {"name": "appoint/resolve", "logical": ["dispute.appoint", "dispute.resolve"]},
        ],
    },
    {
        "id": "Q16",
        "priority": "P0-B",
        "title": "Технический архив и сохранённый спор",
        "steps": [
            {
                "name": "group/dispute state",
                "logical": ["group.detail", "group.membership", "dispute.read"],
            },
        ],
    },
    {
        "id": "Q17",
        "priority": "P0-B",
        "title": "Каноническая проблема и эпизоды",
        "steps": [
            {"name": "report/read", "logical": ["problem.report", "problem.read"]},
        ],
    },
    {
        "id": "Q18",
        "priority": "P0-B",
        "title": "Мини-диалог: сворачивание не согласие",
        "steps": [
            {"name": "list/respond", "logical": ["mini.list", "mini.respond"]},
        ],
    },
    {
        "id": "Q19",
        "priority": "P0-A/B",
        "title": "Профиль новичка, навыки, инструменты",
        "steps": [
            {
                "name": "skills",
                "http": [
                    ("get", "/projects/{project_id}/skills"),
                    ("get", "/projects/{project_id}/skills/me"),
                    ("put", "/projects/{project_id}/skills/me"),
                ],
            },
            {"name": "tools catalog", "logical": ["tools.profile", "tools.update"]},
            {
                "name": "tools UI/alias",
                "absent": (
                    "HTTP-каталог /skills/me/catalogue и /skills/me/tools есть; "
                    "UI выбора инструментов/алиасов не проверялся"
                ),
            },
        ],
    },
    {
        "id": "Q20",
        "priority": "P0-A/B",
        "title": "Пакеты задач, stale/regen, отзыв",
        "steps": [
            {
                "name": "request/read/download",
                "logical": ["package.request", "package.read", "package.download"],
            },
        ],
    },
    {
        "id": "Q21",
        "priority": "P0-A/B",
        "title": "Согласие на внешнюю обработку и revoke до отправки",
        "steps": [
            {
                "name": "memory and consent",
                "http": [
                    ("get", "/projects/{project_id}/memory"),
                    ("post", "/projects/{project_id}/memory/{memory_id}/decisions"),
                ],
            },
            {
                "name": "provider outbound gate",
                "absent": (
                    "транспорт провайдера — внутренний seam, не HTTP baseline; "
                    "реальные вызовы заблокированы (AUD-001/F-05/R-06)"
                ),
            },
        ],
    },
    {
        "id": "Q22",
        "priority": "P0-B",
        "title": "Отзыв памяти, экспорт, перенос между проектами",
        "steps": [
            {
                "name": "revoke",
                "http": [("post", "/projects/{project_id}/memory/{memory_id}/decisions")],
            },
            {"name": "export", "logical": ["data.export"]},
            {"name": "transfer", "logical": ["data.transfer"]},
        ],
    },
    {
        "id": "Q23",
        "priority": "P0-B",
        "title": "Удаление аккаунта без преемника",
        "steps": [
            {"name": "logical delete", "logical": ["data.delete"]},
            {
                "name": "operational backup/retention",
                "absent": (
                    "DELETE /auth/account и retention-тесты есть; реальное "
                    "эксплуатационное удаление/backup не проверялось"
                ),
            },
        ],
    },
    {
        "id": "Q24",
        "priority": "P0-A/B",
        "title": "Защита: критический риск без доказательства",
        "steps": [
            {"name": "defense read/practice", "logical": ["defense.read", "defense.practice"]},
        ],
    },
    {
        "id": "Q25",
        "priority": "P0-A/B",
        "title": "Ошибка AI, resync, отсутствие фиктивного прогресса",
        "steps": [
            {
                "name": "events/snapshot resync",
                "http": [
                    ("get", "/projects/{project_id}/events"),
                    ("get", "/projects/{project_id}/snapshot"),
                ],
            },
            {
                "name": "job error surface",
                "http": [("get", "/projects/{project_id}/jobs/{job_id}")],
            },
            {
                "name": "motion/reduced motion",
                "absent": ("анимаций и UI-состояний в baseline нет — MANUAL/NOT RUN"),
            },
        ],
    },
    {
        "id": "Q26",
        "priority": "P0-B",
        "title": "Соло-проект без события и гостевой вход",
        "steps": [
            {"name": "solo project", "http": [("post", "/projects")]},
            {
                "name": "guest identity",
                "http": [
                    ("post", "/auth/guest"),
                    ("post", "/auth/guest/recover"),
                    ("post", "/auth/guest/register"),
                ],
            },
        ],
    },
    {
        "id": "Q27",
        "priority": "P0-A/B",
        "title": "Большая реализация → пакет, узкий fix допустим",
        "steps": [
            {"name": "package request", "logical": ["package.request"]},
        ],
    },
    {
        "id": "Q28",
        "priority": "P0-A/B",
        "title": "Смена контракта, reconnect, stale пакетов",
        "steps": [
            {
                "name": "technical workspace",
                "http": [
                    ("get", "/projects/{project_id}/technical-workspace"),
                    ("post", "/projects/{project_id}/technical-workspace/resources"),
                    (
                        "post",
                        "/projects/{project_id}/technical-workspace/resources/"
                        "{resource_id}/approve",
                    ),
                ],
            },
            {
                "name": "contract revision impact",
                "http": [
                    (
                        "post",
                        "/projects/{project_id}/technical-workspace/resources/"
                        "{resource_id}/revisions",
                    ),
                    (
                        "get",
                        "/projects/{project_id}/technical-workspace/revisions/{revision_id}/impact",
                    ),
                ],
            },
            {"name": "reconnect/resync", "http": [("get", "/projects/{project_id}/events")]},
            {"name": "stale packages", "logical": ["package.read"]},
        ],
    },
    {
        "id": "Q29",
        "priority": "P0-B",
        "title": "Restore backup с удалённой памятью",
        "steps": [
            {
                "name": "restore/tombstones",
                "absent": (
                    "техническая зона Айдара (backup/retention); вне HTTP-продукта, "
                    "продуктовый outcome проверяется после интеграции"
                ),
            },
        ],
        "verdict_override": "NOT_RUN",
    },
    {
        "id": "Q30",
        "priority": "P0-A/B",
        "title": "Полный путь после merge",
        "steps": [
            {
                "name": "integrated browser path",
                "absent": (
                    "браузерный E2E на c24f844 заблокирован D-002/D-003: нет входа "
                    "и X-Hakai-CSRF; реальный провайдер не допущен"
                ),
            },
        ],
        "verdict_override": "NOT_RUN",
    },
]


LOGICAL_HTTP = {
    "governance.read": ("get", "/api/v1/projects/{project_id}/governance"),
    "governance.propose": ("post", "/api/v1/projects/{project_id}/governance/proposals"),
    "governance.vote": (
        "post",
        "/api/v1/projects/{project_id}/governance/proposals/{proposal_id}/votes",
    ),
    "governance.delegate": (
        "post",
        "/api/v1/projects/{project_id}/governance/delegations/{delegation_id}/{action}",
    ),
    "mentor.summary": ("get", "/api/v1/projects/{project_id}/mentor/summary"),
    "mentor.question": ("get", "/api/v1/projects/{project_id}/mentor/questions"),
    "group.list": ("get", "/api/v1/projects/{project_id}/discussions"),
    "group.propose": ("post", "/api/v1/projects/{project_id}/discussion-proposals"),
    "group.consent": (
        "post",
        "/api/v1/projects/{project_id}/discussions/{group_id}/invitations",
    ),
    "group.detail": ("get", "/api/v1/projects/{project_id}/discussions/{group_id}"),
    "group.membership": (
        "get",
        "/api/v1/projects/{project_id}/discussions/{group_id}/members",
    ),
    "group.close_propose": (
        "post",
        "/api/v1/projects/{project_id}/discussions/{group_id}/close-proposals",
    ),
    "group.close_vote": (
        "post",
        "/api/v1/projects/{project_id}/discussion-proposals/{proposal_id}/decisions",
    ),
    "group.reopen": ("post", "/api/v1/projects/{project_id}/discussion-reopen-proposals"),
    "dispute.read": (
        "get",
        "/api/v1/projects/{project_id}/discussion-disputes/{dispute_id}",
    ),
    "dispute.appoint": (
        "post",
        "/api/v1/projects/{project_id}/discussion-disputes/{dispute_id}/recusals",
    ),
    "dispute.resolve": (
        "post",
        "/api/v1/projects/{project_id}/discussion-disputes/{dispute_id}/actions",
    ),
    "problem.read": (
        "get",
        "/api/v1/projects/{project_id}/discussion-proposals/{proposal_id}",
    ),
    "problem.report": ("post", "/api/v1/projects/{project_id}/discussion-proposals"),
    "mini.list": ("get", "/api/v1/projects/{project_id}/mini-dialogues"),
    "mini.respond": (
        "post",
        "/api/v1/projects/{project_id}/mini-dialogues/{question_id}/actions",
    ),
    "tools.profile": ("get", "/api/v1/projects/{project_id}/skills/me/tools"),
    "tools.update": (
        "put",
        "/api/v1/projects/{project_id}/skills/me/tools/{tool_id}",
    ),
    "package.request": ("post", "/api/v1/projects/{project_id}/work-packages"),
    "package.read": (
        "get",
        "/api/v1/projects/{project_id}/work-packages/{package_id}",
    ),
    "package.download": (
        "get",
        "/api/v1/projects/{project_id}/work-packages/{package_id}/download",
    ),
    "defense.read": ("get", "/api/v1/projects/{project_id}/defense"),
    "defense.practice": ("post", "/api/v1/projects/{project_id}/defense/practice"),
    "data.consent": ("post", "/api/v1/projects/{project_id}/external-processing/consent"),
    "data.export": ("post", "/api/v1/projects/{project_id}/data/exports"),
    "data.delete": ("delete", "/api/v1/auth/account"),
    "data.transfer": ("post", "/api/v1/projects/{project_id}/data/transfers"),
}


def load_openapi() -> dict[tuple[str, str], dict]:
    """Возвращает {(method, path): operation} для живого OpenAPI приложения."""
    from backend.main import app

    data = app.openapi()
    operations = {}
    for path, methods in data["paths"].items():
        for method, operation in methods.items():
            operations[(method.upper(), path)] = operation
    return operations


def load_logical_ops() -> set[str]:
    data = json.loads(OPERATIONS_PATH.read_text(encoding="utf-8"))
    return {operation["op"] for operation in data["operations"]}


def step_status(step: dict, openapi: dict, logical: set[str]) -> tuple[str, list[str]]:
    """Классифицирует один шаг: (статус, отсутствующие элементы)."""
    if "absent" in step:
        return "ABSENT", []
    missing = []
    if "http" in step:
        for method, path in step["http"]:
            full = "/api/v1" + path
            if (method.upper(), full) not in openapi:
                missing.append(f"{method.upper()} {full}")
        return ("MISSING" if missing else "ACTUAL"), missing
    if "logical" in step:
        unknown = [op for op in step["logical"] if op not in logical]
        if unknown:
            raise ValueError(f"unknown logical operation: {unknown}")
        for op in step["logical"]:
            mapping = LOGICAL_HTTP.get(op)
            if mapping is None:
                return "LOGICAL_ONLY", []
            method, path = mapping
            if (method.upper(), path) not in openapi:
                return "LOGICAL_ONLY", [f"{op} -> {method.upper()} {path}"]
        return "ACTUAL", []
    raise ValueError(f"step without source: {step['name']}")


def case_verdict(case: dict, statuses: list[str]) -> str:
    if case.get("verdict_override"):
        return case["verdict_override"]
    actual = statuses.count("ACTUAL")
    rest = [status for status in statuses if status != "ACTUAL"]
    if actual == len(statuses):
        return "ACTUAL"
    if actual == 0:
        if statuses and all(status == "LOGICAL_ONLY" for status in statuses):
            return "LOGICAL_ONLY"
        return "ABSENT"
    if rest:
        return "PARTIAL"
    return "ACTUAL"


def main() -> None:
    openapi = load_openapi()
    logical = load_logical_ops()
    rows = []
    verdicts: dict[str, str] = {}

    for case in CASES:
        statuses = []
        case_rows = []
        for step in case["steps"]:
            status, missing = step_status(step, openapi, logical)
            statuses.append(status)
            if "http" in step:
                for method, path in step["http"]:
                    full = "/api/v1" + path
                    exists = (method.upper(), full) in openapi
                    case_rows.append(
                        {
                            "case_id": case["id"],
                            "priority": case["priority"],
                            "case_title": case["title"],
                            "step": step["name"],
                            "kind": "http",
                            "method": method.upper(),
                            "path": full,
                            "exists_baseline": "yes" if exists else "NO",
                            "logical_op": "",
                            "auth_csrf_role": AUTH_READ if method == "get" else AUTH_WRITE,
                            "case_verdict": "",
                            "note": "" if exists else "отсутствует в живом OpenAPI",
                        }
                    )
            elif "logical" in step:
                for op in step["logical"]:
                    mapping = LOGICAL_HTTP.get(op)
                    exists = bool(
                        mapping and (mapping[0].upper(), mapping[1]) in openapi
                    )
                    case_rows.append(
                        {
                            "case_id": case["id"],
                            "priority": case["priority"],
                            "case_title": case["title"],
                            "step": step["name"],
                            "kind": "logical",
                            "method": mapping[0].upper() if mapping else "",
                            "path": mapping[1] if mapping else "",
                            "exists_baseline": "yes" if exists else "not_http",
                            "logical_op": op,
                            "auth_csrf_role": "server-side; actor из сессии, не из client",
                            "case_verdict": "",
                            "note": (
                                "logical op mapped to HTTP "
                                + " ".join(mapping)
                                if mapping
                                else "предложенный logical-контракт, не HTTP endpoint"
                            ),
                        }
                    )
            else:
                case_rows.append(
                    {
                        "case_id": case["id"],
                        "priority": case["priority"],
                        "case_title": case["title"],
                        "step": step["name"],
                        "kind": "absent",
                        "method": "",
                        "path": "",
                        "exists_baseline": "no",
                        "logical_op": "",
                        "auth_csrf_role": "",
                        "case_verdict": "",
                        "note": step["absent"],
                    }
                )
        verdict = case_verdict(case, statuses)
        verdicts[case["id"]] = verdict
        for row in case_rows:
            row["case_verdict"] = verdict
        rows.extend(case_rows)

    OUTPUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    counts: dict[str, list[str]] = {}
    for case_id, verdict in verdicts.items():
        counts.setdefault(verdict, []).append(case_id)
    summary_lines = [
        f"WP1 capability map — re-baseline 18.12.2026 ({OPENAPI_SOURCE})",
        f"Live OpenAPI: {len(openapi)} operations",
        f"Logical contract: {OPERATIONS_PATH.relative_to(ROOT)}",
        "",
        "Verdicts (case counts):",
    ]
    for verdict in ("ACTUAL", "PARTIAL", "LOGICAL_ONLY", "ABSENT", "NOT_RUN"):
        case_ids = counts.get(verdict, [])
        joined = ", ".join(sorted(case_ids)) or "-"
        summary_lines.append(f"  {verdict}: {len(case_ids)} -> {joined}")
    summary_lines += [
        "",
        "Правило: ACTUAL/PARTIAL — только про наличие маршрутов, не про PASS.",
        "Наличие маршрута не доказывает поведение, UI или реальный AI; см. PRODUCT_ACCEPTANCE.csv.",
    ]
    OUTPUT_SUMMARY.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    print("\n".join(summary_lines))
    print(f"\nCSV: {OUTPUT_CSV.relative_to(ROOT)} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
