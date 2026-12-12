"""Recipient-scoped internal inbox and explicit read acknowledgements."""

import json
from sqlite3 import Connection

from backend.services.errors import DomainError, not_found
from backend.services.sync_feed import decode_cursor, encode_cursor
from backend.services.sync_publish import NOTIFICATION_KINDS, marker, stamp

MESSAGES = {
    "member_joined": "Участник подтверждён в составе проекта.",
    "role_assigned": "Согласована рабочая роль. Проверьте текущие назначения.",
    "task_assigned": "Изменилось назначение рабочей задачи.",
    "task_started": "Начата связанная рабочая задача.",
    "task_blocked": "Заблокирована связанная задача. Проверьте причины блокировки.",
    "blocker_resolved": "Устранена причина блокировки связанной задачи.",
    "review_requested": "Результат ожидает вашей проверки.",
    "changes_requested": "Результат возвращён на доработку.",
    "task_completed": "Завершена связанная рабочая задача.",
    "task_reopened": "Рабочая задача переоткрыта.",
    "task_canceled": "Связанная задача отменена.",
    "task_deferred": "Связанная задача отложена.",
    "task_restored": "Связанная задача возвращена в рабочий план.",
    "task_available": "У связанной задачи сняты препятствия для начала работы.",
    "result_needs_review": "Основание подтверждённого результата изменилось. Нужна проверка.",
    "milestone_confirmed": "Подтверждена контрольная точка.",
    "milestone_needs_review": "Подтверждение контрольной точки потеряло актуальность.",
    "chapter_completed": "Выполнены обязательные критерии главы.",
    "chapter_needs_review": "Глава требует пересмотра.",
    "contract_changed": "Согласована редакция технического контракта. Проверьте затронутую работу.",
    "integration_failed": "Проверка интеграции выявила ошибку.",
    "scenario_needs_review": "Изменился контракт, связанный со сценарием интеграции.",
    "hako_proposal_ready": "Предложение Hako доступно для человеческого решения.",
    "hako_failed": "Операция Hako завершилась ошибкой или недоступна.",
    "defense_review_due": (
        "Приближается сдача или защита. Откройте обзор готовности и проверьте основания."
    ),
    "critical_blocker_reminder": (
        "Причина блокировки ещё открыта. Проверьте следующий шаг в личном обращении Hako."
    ),
    "defense_critical_risk": "Близкий срок и открытая критическая блокировка. "
    "Проверьте обзор готовности и определите достижимую демонстрацию.",
}
VISIBLE = """
    FROM notifications n JOIN project_memberships m
      ON m.project_id=n.project_id AND m.id=n.membership_id
    LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
    WHERE m.user_id=? AND m.state='active' AND n.epoch=coalesce(e.version,0)
      AND EXISTS(SELECT 1 FROM project_memberships lead
                 WHERE lead.project_id=n.project_id AND lead.state='active'
                   AND lead.role='teamlead')
      AND (m.role<>'mentor' OR EXISTS (
        SELECT 1 FROM tasks t JOIN plan_tasks p ON p.task_id=t.id AND p.project_id=t.project_id
        WHERE t.id=n.task_id AND t.project_id=n.project_id
          AND json_extract(t.data,'$.reviewer_membership_id')=m.id
      ))
"""


def _scope(actor: str, project: str | None) -> tuple[str, tuple]:
    return (VISIBLE + " AND n.project_id=?", (actor, project)) if project else (VISIBLE, (actor,))


def unread_count(conn: Connection, actor: str, project: str | None = None) -> int:
    scope, values = _scope(actor, project)
    return conn.execute("SELECT count(*) " + scope + " AND n.read_at IS NULL", values).fetchone()[0]


def list_notifications(conn, actor, project, unread_only, after, limit):
    scope, values = _scope(actor, project)
    head = conn.execute("SELECT coalesce(max(n.activity),0) " + scope, values).fetchone()[0]
    conditions, params = scope, values
    if unread_only:
        conditions += " AND n.read_at IS NULL"
    if after:
        owner, source, unread, boundary = decode_cursor(conn, "notification-page", after)
        if (owner, source, unread) != (actor, project, unread_only):
            raise DomainError("cursor_invalid", "Откройте ленту уведомлений заново.", 409)
        conditions += " AND n.activity<?"
        params += (boundary,)
    rows = conn.execute(
        """SELECT n.id,n.project_id,n.event_id,n.kind,n.severity,n.object_id,n.task_id,
                  n.basis,n.created_at,n.updated_at,n.read_at,n.event_count,n.activity """
        + conditions
        + " ORDER BY n.activity DESC LIMIT ?",
        (*params, limit + 1),
    ).fetchall()
    items = []
    for (
        identifier,
        project_id,
        event_id,
        kind,
        severity,
        obj,
        task,
        basis,
        created,
        updated,
        read,
        count,
        _,
    ) in rows[:limit]:
        items.append(
            {
                "id": identifier,
                "project_id": project_id,
                "event_id": event_id,
                "kind": kind,
                "severity": severity,
                "object_id": obj,
                "task_id": task,
                "basis": {"template": kind, "affected_task_ids": [task] if task else []}
                if kind in {"hako_proposal_ready", "hako_failed"}
                else json.loads(basis),
                "created_at": created,
                "updated_at": updated,
                "read_at": read,
                "event_count": count,
                "message": MESSAGES.get(kind, "Изменение в проекте."),
            }
        )
    pagination = (
        encode_cursor(conn, "notification-page", [actor, project, unread_only, rows[limit - 1][-1]])
        if len(rows) > limit
        else None
    )
    return {
        "items": items,
        "unread_count": unread_count(conn, actor, project),
        "next_after": pagination,
        "read_through": encode_cursor(conn, "notification-read", [actor, project, head]),
    }


def _acknowledge(conn, rows) -> dict:
    if rows:
        at = stamp()
        conn.executemany(
            "UPDATE notifications SET read_at=? WHERE id=?", ((at, row[0]) for row in rows)
        )
        for project, member in {(row[1], row[2]) for row in rows}:
            marker(conn, project, "notifications_changed", subject=member)
    return {"marked_count": len(rows)}


def read_one(conn, actor, identifier):
    row = conn.execute(
        "SELECT n.id,n.project_id,n.membership_id,n.read_at " + VISIBLE + " AND n.id=?",
        (actor, identifier),
    ).fetchone()
    if not row:
        raise not_found("Уведомление")
    return _acknowledge(conn, [row] if row[3] is None else [])


def read_through(conn, actor, cursor):
    owner, project, head = decode_cursor(conn, "notification-read", cursor)
    if owner != actor:
        raise DomainError("cursor_invalid", "Откройте ленту уведомлений заново.", 409)
    scope, values = _scope(actor, project)
    rows = conn.execute(
        "SELECT n.id,n.project_id,n.membership_id "
        + scope
        + " AND n.read_at IS NULL AND n.activity<=?",
        (*values, head),
    ).fetchall()
    return _acknowledge(conn, rows)


def preferences(conn, actor):
    row = conn.execute(
        "SELECT disabled,frequency,version FROM notification_settings WHERE user_id=?", (actor,)
    ).fetchone()
    return (
        {"disabled_types": json.loads(row[0]), "frequency": row[1], "version": row[2]}
        if row
        else {
            "disabled_types": [],
            "frequency": "grouped",
            "version": 0,
        }
    )


def save_preferences(conn, actor, expected, disabled, frequency):
    prior = preferences(conn, actor)
    if prior["version"] != expected:
        raise DomainError("version_conflict", "Перечитайте настройки уведомлений.")
    types = sorted(set(disabled))
    if not set(types) <= NOTIFICATION_KINDS:
        raise DomainError(
            "invalid_notification_type", "Выберите известные некритические типы.", 422
        )
    if prior["disabled_types"] == types and prior["frequency"] == frequency:
        return prior
    conn.execute(
        """INSERT INTO notification_settings VALUES (?,?,?,?) ON CONFLICT(user_id)
           DO UPDATE SET disabled=excluded.disabled,frequency=excluded.frequency,
                         version=excluded.version""",
        (actor, json.dumps(types), frequency, expected + 1),
    )
    for project, member in conn.execute(
        "SELECT project_id,id FROM project_memberships WHERE user_id=? AND state='active'",
        (actor,),
    ):
        marker(conn, project, "notifications_changed", subject=member)
    return preferences(conn, actor)
