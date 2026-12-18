"""An ordered, opt-in practice inside the existing conversation and worker lifecycle."""

import json
from uuid import uuid4

from backend.ai.hako_context import check_material
from backend.database.defense import project_completed
from backend.database.store import encode
from backend.services import conversations, defense, defense_material, governance_policy
from backend.services.errors import DomainError, not_found


def _audience(conn, project, scope, owner):
    return [
        list(row)
        for row in conn.execute(
            """SELECT m.id,m.role,coalesce(e.version,0) FROM project_memberships m
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE m.project_id=? AND m.state='active' AND m.role IN ('member','teamlead')
             AND (?='team' OR m.id=?) ORDER BY m.id""",
            (project, scope, owner),
        )
    ]


def _digest(package):
    # The team package's download token is reader-specific. Its sources are shared.
    return defense._digest({k: v for k, v in package.items() if k != "basis"})


def begin(conn, project, actor, key, body, now):
    member, role, epoch = defense._actor(conn, project, actor, now)
    if role == "mentor":
        raise DomainError(
            "defense_practice_forbidden", "Тренировку начинают участники команды.", 403
        )
    signature = defense._digest(body.model_dump(mode="json"))
    prior = conn.execute(
        """SELECT id,digest FROM defense_records WHERE project_id=? AND member_id=? AND epoch=?
            AND kind='practice' AND request_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if prior:
        if prior[1] != signature:
            raise DomainError("idempotency_conflict", "Ключ связан с другой тренировкой.")
        return view(conn, project, actor, prior[0], now)
    snapshot = defense._projection(conn, project)
    if (
        snapshot["basis"] != body.expected_basis
        or not snapshot["plan_id"]
        or project_completed(conn, project)
    ):
        raise DomainError("version_conflict", "Основание защиты изменилось.")
    package = defense.preparation_package(conn, project, actor, body.scope, now)
    chat = conversations._spaces(conn, project, actor)[int(body.scope == "private")]
    seen = conn.execute(
        "SELECT last_sequence FROM chat_threads WHERE id=?", (chat.thread_id,)
    ).fetchone()
    item = str(uuid4())
    data = {
        "basis": snapshot["basis"],
        "material": _digest(package),
        "index": 0,
        "audience": _audience(conn, project, body.scope, member),
        "thread": chat.thread_id,
        "floor": seen[0] if seen else 0,
        "turn": 0,
        "last_response": None,
        "clarification_length": 0,
    }
    conn.execute(
        "INSERT INTO defense_records VALUES (?,?,?,?,'practice',?,?,?,?,?)",
        (item, project, member, epoch, body.scope, key, signature, encode(data), now),
    )
    return view(conn, project, actor, item, now)


def _read(conn, project, actor, item, now):
    member, role, epoch = governance_policy.identity(conn, project, actor)
    row = conn.execute(
        """SELECT member_id,epoch,scope,snapshot FROM defense_records
           WHERE project_id=? AND id=? AND kind='practice'""",
        (project, item),
    ).fetchone()
    if (
        row is None
        or role == "mentor"
        or (row[2] == "private" and (row[0], row[1]) != (member, epoch))
    ):
        raise not_found("Тренировка")
    saved = json.loads(row[3])
    audience = saved.get("audience")
    if not audience and (row[0], row[1]) != (member, epoch):
        raise not_found("Тренировка")
    if audience and not any(m == member and e == epoch for m, _, e in audience):
        raise not_found("Тренировка")
    stale = {
        "session_id": item,
        "scope": row[2],
        "basis": saved["basis"],
        "status": "stale",
        "phase": "stale",
        "prompts": [],
    }
    # Legacy lists had no frozen roster or boundary on when an answer could be sent.
    # Their chat history remains available to the original audience, never resume blindly.
    if (
        not audience
        or audience != _audience(conn, project, row[2], row[0])
        or saved["basis"] != defense._projection(conn, project)["basis"]
        or project_completed(conn, project)
    ):
        return stale, None, None
    package = defense.preparation_package(conn, project, actor, row[2], now)
    if _digest(package) != saved["material"]:
        return stale, None, None
    access = conversations._access(conn, project, actor, saved["thread"])
    previous = saved["last_response"]
    if previous and not conversations.message_is_visible(conn, access, previous):
        return stale, None, None
    index = saved["index"]
    current = package["practice_prompts"][index : index + 1]
    if length := saved["clarification_length"]:
        last = conn.execute(
            """SELECT body FROM chat_messages WHERE id=? AND thread_id=? AND author_kind='hako'""",
            (previous, access.thread_id),
        ).fetchone()
        if not current or not last or len(last[0]) < length:
            return stale, None, None
        current = [current[0] | {"text": last[0][-length:]}]
    phase = "awaiting_answer" if current else "finished"
    if _pending(conn, project, item):
        phase = "reviewing"
    return (
        {
            **stale,
            "status": "ready",
            "phase": phase,
            "prompts": current,
            "question_index": index if current else None,
            "turn": saved["turn"],
            "clarification": bool(length),
            "last_feedback_id": previous,
        },
        saved,
        package,
    )


def _pending(conn, project, item):
    return conn.execute(
        """SELECT json_extract(input,'$.source_id') FROM ai_jobs
           WHERE project_id=? AND operation='conversation' AND state IN ('queued','running')
             AND json_extract(input,'$.guide.practice_id')=?""",
        (project, item),
    ).fetchone()


def view(conn, project, actor, item, now):
    return _read(conn, project, actor, item, now)[0]


def question(conn, project, actor, guide, source, access, now, team_basis):
    item = guide.get("practice_id")
    index = guide.get("question_index")
    if not item or index is None:
        raise DomainError("defense_question_required", "Укажите тренировку и номер вопроса.", 422)
    view, saved, package = _read(conn, project, actor, item, now)
    if view["scope"] != ("private" if access.thread.subject_id else "team"):
        raise not_found("Тренировка")
    if saved is None or saved["thread"] != access.thread_id:
        raise DomainError("context_changed", "Основание тренировки изменилось.")
    active = _pending(conn, project, item)
    if active and active[0] != source["id"]:
        raise DomainError("defense_review_pending", "Дождитесь отзыва на текущий ответ.")
    if index != view["question_index"] or source["sequence"] <= saved["floor"]:
        raise DomainError("defense_turn_changed", "Ответьте на текущий вопрос тренировки.")
    context = defense_material.question_context(package, view["prompts"][0])
    context.update(basis=view["basis"], turn=view["turn"], clarification=view["clarification"])
    if view["clarification"]:
        row = conn.execute(
            """SELECT a.id,a.body,f.id,f.body,b.first_sequence FROM chat_messages f
               JOIN chat_messages a ON a.id=f.reply_to AND a.thread_id=f.thread_id
               LEFT JOIN chat_team_answer_basis b ON b.thread_id=f.thread_id AND b.response_id=f.id
               WHERE f.id=? AND f.thread_id=?""",
            (view["last_feedback_id"], access.thread_id),
        ).fetchone()
        if not row or not conversations.message_is_visible(conn, access, row[0]):
            raise DomainError("context_changed", "Основание тренировки изменилось.")
        if team_basis is not None:
            if row[4] is None or row[4] <= access.floor:
                raise DomainError("context_changed", "Основание тренировки изменилось.")
            team_basis["source_ids"].extend([row[0], row[2]])
            team_basis["first_sequence"] = min(team_basis["first_sequence"], row[4])
        context["previous_answer"] = row[1]
        context["previous_feedback"] = row[3]
    check_material(context)
    return context


def advance(conn, job, response, sequence, result):
    """Called after the final lease and projection checks, in the answer transaction."""
    guide = json.loads(job["input"]).get("guide", {})
    if guide.get("purpose") != "defense_review":
        return
    item = guide["practice_id"]
    row = conn.execute(
        "SELECT snapshot FROM defense_records WHERE project_id=? AND id=? AND kind='practice'",
        (job["project_id"], item),
    ).fetchone()
    if not row:
        raise DomainError("context_changed", "Основание тренировки изменилось.")
    saved = json.loads(row[0])
    if saved.get("index") != guide["question_index"] or saved["floor"] >= sequence:
        raise DomainError("defense_turn_changed", "Изменился вопрос тренировки.")
    follow_up = (result.get("defense_feedback") or {}).get("follow_up")
    saved.update(
        floor=sequence,
        last_response=response,
        turn=saved["turn"] + 1,
        clarification_length=len(follow_up or ""),
    )
    if not follow_up:
        saved["index"] += 1
    conn.execute("UPDATE defense_records SET snapshot=? WHERE id=?", (encode(saved), item))
