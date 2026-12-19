"""Optional, local-only training environment. Uses real HTTP and creates NEW users/projects; never place fixtures in a real project."""

import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from urllib.parse import urlparse

import httpx

import qa.harness.smoke_live as base
from qa.harness.smoke_live import API, CASE_TEXT, assignment, item, option, require


def seed(url):
    address = urlparse(url)
    if address.scheme != "http" or address.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit("Training fixtures require a loopback URL")
    lead, member = (
        httpx.Client(base_url=url, headers={"X-Hakai-CSRF": "1"}, trust_env=False, timeout=30)
        for _ in range(2)
    )
    role_names = {}
    token = secrets.token_hex(4)
    for s, k, d in [(lead, "lead", "Ари"), (member, "review", "Мира")]:
        login = f"hako_{k}_{token}"
        password = secrets.token_urlsafe(18)
        require(
            s.post(
                API + "/auth/register",
                json={"username": login, "password": password, "display_name": d},
            ),
            201,
            "register local training account",
        )
        role_names[k] = {"username": login, "password": password}
    checks = []
    base.BEGIN = (datetime.now(UTC) + timedelta(days=1)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    EVENT = {
        **base.EVENT,
        "event_name": "Архипелаг идей",
        "team_name": "Мастерская",
        "starts_at": base.minute(0),
        "submission_deadline": base.minute(1440),
        "defense_at": base.minute(1500),
    }
    SKILLS = {**base.SKILLS, "availability": [base.window(0, 120)]}
    project = require(
        lead.post(
            API + "/projects",
            json={
                "name": "Архипелаг идей · практикум",
                "description": "Учебные данные в настоящем локальном API. Действия сохраняются в SQLite.",
            },
        ),
        201,
        "project",
    ).json()
    path = API + "/projects/" + project["id"]

    require(
        lead.put(path + "/event", json={"expected_version": 0, "event": EVENT}),
        200,
        "event",
    )
    require(
        lead.put(path + "/skills/me", json={"expected_version": 0, "data": SKILLS}),
        200,
        "lead skills",
    )

    for session, name, role in [(member, "member", "member")]:
        invite = require(
            lead.post(path + "/invitations", json={"role": role}), 201, "invite " + name
        ).json()
        pending = require(
            session.post(API + "/invitations/accept", json={"token": invite["token"]}),
            200,
            "accept " + name,
        ).json()
        require(
            lead.patch(path + "/members/" + pending["id"], json={"action": "approve"}),
            200,
            "approve " + name,
        )
        if role == "member":
            require(
                session.put(path + "/skills/me", json={"expected_version": 0, "data": SKILLS}),
                200,
                "member skills",
            )

    members = require(lead.get(path + "/members"), 200, "members").json()
    owner = next(m["id"] for m in members if m["role"] == "teamlead")
    reviewer = next(m["id"] for m in members if m["role"] == "member")
    case = require(
        lead.post(path + "/case/manual", json={"expected_version": 0, "text": CASE_TEXT}),
        201,
        "case",
    ).json()
    require(
        lead.put(
            path + "/requirements/draft",
            json={
                "case_version_id": case["id"],
                "expected_version": 0,
                "items": [item(case)],
                "reason": "",
            },
        ),
        200,
        "requirements draft",
    )
    published = require(
        lead.post(
            path + "/requirements/approve",
            headers={"Idempotency-Key": "req-approve"},
            json={
                "case_version_id": case["id"],
                "expected_version": 1,
                "reason": "Confirmed against the case",
            },
        ),
        200,
        "requirements approve",
    ).json()
    req = published["items"][0]["id"]

    lobby = require(lead.get(path + "/lobby"), 200, "lobby").json()
    confirmation = require(
        lead.post(
            path + "/lobby/confirm-team",
            json={"expected_version": lobby["lobby_version"], "reason": "Roster checked"},
        ),
        200,
        "lobby confirm",
    ).json()
    roles = require(
        lead.put(
            path + "/working-roles/draft",
            json={
                "expected_version": 0,
                "phase": "preliminary",
                "assignments": [assignment(m, req) for m in members if m["role"] != "mentor"],
            },
        ),
        200,
        "roles draft",
    ).json()
    roles_approved = require(
        lead.post(
            path + "/working-roles/approve",
            headers={"Idempotency-Key": "roles-approve"},
            json={"reason": "Roster checked", "expected_version": roles["version"]},
        ),
        200,
        "roles approve",
    ).json()

    concepts = require(
        lead.put(
            path + "/concepts",
            json={
                "expected_version": 0,
                "concepts": [option(req, "Planner"), option(req, "Notebook")],
            },
        ),
        200,
        "concepts",
    ).json()
    chosen, declined = concepts["data"]["concepts"]
    selected = require(
        lead.post(
            path + "/concepts/" + chosen["id"] + "/select",
            headers={"Idempotency-Key": "concept-select"},
            json={"reason": "Human selection", "expected_version": concepts["version"]},
        ),
        200,
        "concept select",
    )
    reconfirmed = require(
        lead.post(
            path + "/working-roles/reconfirm",
            headers={"Idempotency-Key": "roles-reconfirm"},
            json={
                "reason": "Refine after concept selection",
                "expected_version": roles_approved["version"],
            },
        ),
        200,
        "roles reconfirm",
    ).json()
    passport_draft = require(
        lead.put(
            path + "/passport/draft",
            json={
                "expected_version": 0,
                "delivery_format": "Repository and demo",
                "success_criteria": [{"requirement_id": req, "check": "Verify published README"}],
                "excluded_features": ["Notifications"],
                "evidence_limits": ["Prototype only"],
            },
        ),
        200,
        "passport draft",
    )
    passport = require(
        lead.post(
            path + "/passport/approve",
            headers={"Idempotency-Key": "passport-approve"},
            json={
                "reason": "Passport checked",
                "expected_version": passport_draft.json()["version"],
            },
        ),
        200,
        "passport approve",
    ).json()
    valid = base.plan_content(owner, reviewer, req)
    valid["tasks"][0].update(
        title="Собрать прототип маяка",
        description="Представить первый работающий экран и подготовить проверяемый результат.",
        goal="Открыть безопасный путь в гавань",
    )
    valid["tasks"][1].update(
        reviewer_membership_id=reviewer,
        title="Проверить маршрут",
        description="Проверить результат после приёмки прототипа.",
    )
    # Four real cards in the approved training plan. Both extras are assigned
    # to the other member; they consume that member's own free working window.
    valid["tasks"].extend(
        [
            base.task(
                "C",
                reviewer,
                req,
                0,
                20,
                title="Составить схему причала",
                description="Нанести вход, причал и выход на одну схему.",
                goal="Передать команде понятный ориентир",
                direction="Дизайн",
                expected_result="Схема причала с легендой",
                acceptance_criteria=["На схеме подписаны вход, причал и выход"],
                verification_method="Сверить три подписи с легендой",
                confirmation_policy="reviewer",
                reviewer_membership_id=owner,
            ),
            base.task(
                "D",
                reviewer,
                req,
                20,
                45,
                title="Подготовить карточку экспедиции",
                description="Записать шаги демонстрации и признаки успешного прибытия.",
                goal="Проверить путь от входа до результата",
                direction="Демонстрация",
                expected_result="Карточка экспедиции",
                depends_on=["C"],
                acceptance_criteria=[
                    "Есть точка старта, последовательность действий и ожидаемый результат"
                ],
                verification_method="Повторить шаги по карточке",
                confirmation_policy="reviewer",
                reviewer_membership_id=owner,
            ),
        ]
    )
    valid["milestones"][0]["title"] = "Открытие маяка"
    draft_plan = require(
        lead.put(
            path + "/plan/draft",
            json={
                "passport_id": passport["id"],
                "plan": valid,
                "expected_version": 0,
                "reason": "Valid plan",
            },
        ),
        200,
        "plan draft",
    ).json()
    approved = require(
        lead.post(
            path + "/plan/approve",
            headers={"Idempotency-Key": "plan-approve"},
            json={"expected_version": draft_plan["version"], "reason": "Human approval"},
        ),
        200,
        "plan approve",
    ).json()
    state = require(lead.get(path + "/plan"), 200, "plan state").json()
    lead.close()
    member.close()
    return role_names


if __name__ == "__main__":
    import json

    print(
        json.dumps(
            seed("http://127.0.0.1:" + __import__("os").environ.get("HAKAI_PORT", "8000")),
            ensure_ascii=False,
            indent=2,
        )
    )
