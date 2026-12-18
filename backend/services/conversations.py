"""Project conversations, scoped history and atomic append."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import islice
from sqlite3 import Connection, Row
from uuid import UUID, uuid4, uuid5

from backend.ai.hako_conversation import (
    AuthorKind,
    Member,
    Message,
    MessageInput,
    SourceRef,
    Thread,
    ThreadKind,
    participant_message,
)
from backend.database.store import encode
from backend.services import sync_feed, sync_publish
from backend.services.errors import DomainError, not_found

THREAD_NAMESPACE = UUID("cad74ec9-4cca-4dcf-aa60-da31adb28719")
RATE_WINDOW = 60
RATE_LIMIT = 20

# Same project and current approved working plan. Chat is restricted to team roles.
APPROVED_TASK = """FROM plan_tasks pt JOIN plan_versions pv
    ON pv.id=pt.plan_id AND pv.project_id=pt.project_id
    WHERE pv.state='approved'"""


@dataclass(frozen=True, slots=True)
class ChatAccess:
    thread_id: str
    thread: Thread
    member: Member
    role: str
    epoch: int
    floor: int


def _thread_id(thread: Thread) -> str:
    return str(uuid5(THREAD_NAMESPACE, f"{thread.project_id}/{thread.kind}/{thread.subject_id}"))


def _spaces(conn: Connection, project: str, actor: str) -> tuple[ChatAccess, ChatAccess]:
    membership, role, epoch = sync_feed.scope_for(conn, project, actor)
    admission = conn.execute(
        "SELECT team_floor,private_floor FROM chat_admissions WHERE membership_id=?",
        (membership,),
    ).fetchone()
    if role not in {"member", "teamlead"} or admission is None:
        raise DomainError("forbidden", "Чаты доступны действующим участникам команды.", 403)
    member = Member(UUID(project), UUID(membership))
    team = Thread(member.project_id, ThreadKind.TEAM)
    private = Thread.private(member.project_id, member.membership_id)
    return (
        ChatAccess(_thread_id(team), team, member, role, epoch, admission[0]),
        ChatAccess(_thread_id(private), private, member, role, epoch, admission[1]),
    )


def list_spaces(conn: Connection, project: str, actor: str) -> list[dict]:
    return [
        {"id": access.thread_id, "project_id": project, "kind": access.thread.kind}
        for access in _spaces(conn, project, actor)
    ]


def _access(conn: Connection, project: str, actor: str, thread_id: str) -> ChatAccess:
    for access in _spaces(conn, project, actor):
        if access.thread_id == thread_id:
            return access
    raise not_found("Чат")


def _task(conn: Connection, access: ChatAccess, task_id: UUID | None) -> SourceRef | None:
    if task_id is None:
        return None
    if access.thread.kind is not ThreadKind.PRIVATE:
        raise DomainError("chat_task_requires_private", "Выберите личный чат.", 422)
    project = str(access.thread.project_id)
    row = conn.execute(
        f"SELECT pv.version {APPROVED_TASK} AND pt.project_id=? AND pt.task_id=?",
        (project, str(task_id)),
    ).fetchone()
    if row is None:
        raise not_found("Задача рабочего плана")
    return SourceRef(access.thread.project_id, task_id, row[0])


def _scope_tag(conn: Connection, access: ChatAccess, task_id: UUID | None) -> str:
    # The digest of a signed scope is opaque and unforgeable without sync_secret.
    scope = [
        str(access.thread.project_id),
        access.thread_id,
        str(access.member.membership_id),
        access.role,
        access.epoch,
        access.floor,
        str(task_id) if task_id else None,
    ]
    signed = sync_feed.encode_cursor(conn, "chat-history-scope", scope)
    return hashlib.sha256(signed.encode()).hexdigest()


def team_source_sequence(alias: str) -> str:
    """Earliest input of a team answer, or zero when it has no proven basis."""
    return f"""CASE WHEN {alias}.author_kind='hako' THEN
        coalesce((SELECT b.first_sequence FROM chat_team_answer_basis b
                  WHERE b.thread_id={alias}.thread_id AND b.response_id={alias}.id),0)
        ELSE {alias}.sequence END"""


def _private_reply_allowed(conn: Connection, alias: str, floor: int) -> str:
    """Check current consent for direct and inherited memory in stored Hako replies."""
    if conn.execute("PRAGMA user_version").fetchone()[0] < 17:
        return "1"
    return f"""({alias}.author_kind<>'hako' OR NOT EXISTS (
        SELECT 1 FROM chat_answer_jobs l JOIN ai_jobs j ON j.id=l.job_id
        WHERE l.response_id={alias}.id AND l.thread_id={alias}.thread_id AND (
            EXISTS (
                SELECT 1 FROM json_each(j.input) basis
                JOIN json_each(CASE WHEN basis.type='array' THEN basis.value ELSE '[]' END) ref
                LEFT JOIN hako_memory_revisions r
                  ON r.id=json_extract(ref.value,'$[0]')
                 AND r.version=json_extract(ref.value,'$[1]')
                 AND r.project_id=l.project_id AND r.member_id=l.member_id
                WHERE basis.key IN ('memory_refs','history_memory_refs')
                  AND (r.state IS NOT 'consented' OR r.source_version<={int(floor)})
            ) OR EXISTS (
                SELECT 1 FROM hako_memory_revisions r
                WHERE r.project_id=l.project_id AND r.member_id=l.member_id
                  AND r.source_id=l.source_id AND r.state IN ('deleted','superseded')
            )
        )
    ))"""


def _visible_after(conn: Connection, access: ChatAccess, alias: str) -> str:
    if access.thread.kind is ThreadKind.TEAM:
        return f"({team_source_sequence(alias)})>?"
    return f"{alias}.sequence>? AND {_private_reply_allowed(conn, alias, access.floor)}"


def response_lineage(conn, thread, identifier):
    """Only proven generated messages or separately recorded local mini questions."""
    from backend.services.external_processing import dependencies, verified_history_origin

    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 16:
        return None
    row = conn.execute(
        """SELECT j.id,j.input,j.fingerprint,l.source_id,l.member_id
           FROM chat_answer_jobs l JOIN ai_jobs j ON j.id=l.job_id AND j.project_id=l.project_id
           JOIN chat_messages m ON m.thread_id=l.thread_id AND m.id=l.response_id
           JOIN chat_messages s ON s.thread_id=l.thread_id AND s.id=l.source_id
           JOIN project_memberships a ON a.id=l.member_id AND a.user_id=j.actor_id
           WHERE l.thread_id=? AND l.response_id=? AND j.operation='conversation'
             AND j.state='succeeded' AND m.reply_to=l.source_id AND m.author_kind='hako'
             AND s.author_kind='participant' AND s.author_id=l.member_id
             AND a.project_id=l.project_id AND s.sequence<m.sequence""",
        (thread, identifier),
    ).fetchone()
    if not row:
        if (
            version >= 19
            and conn.execute(
                "SELECT 1 FROM chat_mini_questions WHERE thread_id=? AND question_id=?",
                (thread, identifier),
            ).fetchone()
        ):
            return {}
        return None
    job, raw, fingerprint, source, member = row
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return None
    if (
        payload.get("thread_id") != thread
        or payload.get("source_id") != source
        or payload.get("member_id") != member
        or not verified_history_origin(conn, job, raw, fingerprint)
    ):
        return None
    return dependencies(conn, job, payload)


def _proven(conn, row):
    return (
        row["author_kind"] != "hako"
        or response_lineage(conn, row["thread_id"], row["id"]) is not None
    )


def message_is_visible(conn: Connection, access: ChatAccess, message_id: str) -> bool:
    row = conn.execute(
        "SELECT m.author_kind FROM chat_messages m WHERE m.thread_id=? AND m.id=? "
        f"AND {_visible_after(conn, access, 'm')}",
        (access.thread_id, message_id, access.floor),
    ).fetchone()
    return row is not None and (
        row[0] != "hako" or response_lineage(conn, access.thread_id, message_id) is not None
    )


def _message_select(conn: Connection, access: ChatAccess) -> str:
    # Historical links are resolved against today's working plan and the reader's history floor.
    parent = (
        team_source_sequence("p")
        if access.thread.kind is ThreadKind.TEAM
        else f"CASE WHEN {_private_reply_allowed(conn, 'p', access.floor)} THEN p.sequence END"
    )
    return f"""SELECT m.*,
        CASE WHEN EXISTS (SELECT 1 {APPROVED_TASK}
            AND pt.project_id=m.project_id AND pt.task_id=m.task_id)
            THEN m.task_id END AS visible_task,
        (SELECT {parent} FROM chat_messages p
         WHERE p.thread_id=m.thread_id AND p.id=m.reply_to) AS parent_sequence
        FROM chat_messages m"""


def _public(conn: Connection, row: Row, access: ChatAccess) -> dict:
    parent_visible = (row["parent_sequence"] or 0) > access.floor and message_is_visible(
        conn, access, row["reply_to"]
    )
    return {
        "id": row["id"],
        "thread_id": row["thread_id"],
        "author_id": row["author_id"],
        "author_kind": row["author_kind"],
        "created_at": row["created_at"],
        "body": row["body"],
        "task_id": row["visible_task"],
        "reply_to": row["reply_to"] if parent_visible else None,
    }


def history(
    conn: Connection,
    project: str,
    actor: str,
    thread_id: str,
    task_id: UUID | None,
    cursor: str | None,
    limit: int,
) -> dict:
    conn.row_factory = Row
    access = _access(conn, project, actor, thread_id)
    _task(conn, access, task_id)
    task_filter = "" if task_id is None else " AND m.task_id=?"
    params = (thread_id, access.floor, *((str(task_id),) if task_id else ()))
    scope = _scope_tag(conn, access, task_id)
    visibility = _visible_after(conn, access, "m")
    if cursor:
        data = sync_feed.decode_cursor(conn, "chat-history", cursor)
        if len(data) != 2 or data[0] != scope or not isinstance(data[1], str):
            raise DomainError("cursor_invalid", "Откройте историю чата заново.", 409)
        boundary = conn.execute(
            "SELECT m.sequence,m.id,m.thread_id,m.author_kind "
            f"FROM chat_messages m WHERE m.thread_id=? AND {visibility}"
            + task_filter
            + " AND m.history_key=?",
            (*params, data[1]),
        ).fetchone()
        if boundary is None or not _proven(conn, boundary):
            raise DomainError("cursor_invalid", "Откройте историю чата заново.", 409)
        task_filter += " AND m.sequence<?"
        params = (*params, boundary[0])
    rows = conn.execute(
        _message_select(conn, access)
        + f" WHERE m.thread_id=? AND {visibility}"
        + task_filter
        + " ORDER BY m.sequence DESC",
        params,
    )
    rows = list(islice((row for row in rows if _proven(conn, row)), limit + 1))
    page = rows[:limit]
    return {
        "messages": [_public(conn, row, access) for row in page],
        "next_cursor": sync_feed.encode_cursor(
            conn, "chat-history", [scope, page[-1]["history_key"]]
        )
        if len(rows) > limit
        else None,
    }


def export_private_history(conn: Connection, scope: ChatAccess) -> list[dict]:
    if scope.thread.kind is not ThreadKind.PRIVATE:
        raise not_found("Личная история")
    conn.row_factory = Row
    rows = conn.execute(
        _message_select(conn, scope)
        + f" WHERE m.thread_id=? AND {_visible_after(conn, scope, 'm')} ORDER BY m.sequence",
        (scope.thread_id, scope.floor),
    )
    return [_public(conn, row, scope) for row in rows if _proven(conn, row)]


def _parent(conn: Connection, access: ChatAccess, reply_to: UUID | None) -> Message | None:
    if reply_to is None:
        return None
    row = conn.execute(
        "SELECT * FROM chat_messages m WHERE m.thread_id=? AND m.id=? "
        f"AND {_visible_after(conn, access, 'm')}",
        (access.thread_id, str(reply_to), access.floor),
    ).fetchone()
    if row is None or not _proven(conn, row):
        raise not_found("Сообщение")
    return Message(
        UUID(row["id"]),
        access.thread,
        row["sequence"],
        datetime.fromisoformat(row["created_at"]),
        row["body"],
        AuthorKind(row["author_kind"]),
        UUID(row["author_id"]) if row["author_id"] else None,
    )


def private_request_id(thread_id: str, key: str) -> str:
    return hashlib.sha256(encode([thread_id, key]).encode()).hexdigest()


def next_sequence(conn: Connection, access: ChatAccess) -> int:
    """A closed backup may predate the first message recorded in the deletion ledger."""
    private = access.thread.kind is ThreadKind.PRIVATE
    erased = 0
    if private and conn.execute("PRAGMA user_version").fetchone()[0] >= 43:
        erased = conn.execute(
            """SELECT coalesce(max(version),0) FROM privacy_revocations
               WHERE kind='history' AND target=?""",
            (access.thread_id,),
        ).fetchone()[0]
    return conn.execute(
        """INSERT INTO chat_threads (id,project_id,kind,owner_id,last_sequence)
           VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               last_sequence=max(chat_threads.last_sequence+1,excluded.last_sequence)
           RETURNING last_sequence""",
        (
            access.thread_id,
            str(access.thread.project_id),
            access.thread.kind,
            str(access.member.membership_id) if private else None,
            erased + 1,
        ),
    ).fetchone()[0]


def append(
    conn: Connection, project: str, actor: str, thread_id: str, body: MessageInput, key: str
) -> dict:
    conn.row_factory = Row
    access = _access(conn, project, actor, thread_id)
    parent = _parent(conn, access, body.reply_to)
    private = access.thread.kind is ThreadKind.PRIVATE
    question = None
    if private and parent is not None and parent.author_kind is AuthorKind.HAKO:
        from backend.services import hako_mini

        question = hako_mini.reply_question(conn, access, str(parent.id))
        if question is not None:
            task_id = UUID(question["task_id"])
            if body.task_id is not None and body.task_id != task_id:
                raise DomainError("invalid_mini_task", "Ответ относится к другой задаче.", 422)
            body = body.model_copy(update={"task_id": task_id})
    task = _task(conn, access, body.task_id)
    member_id = str(access.member.membership_id)
    digest = hashlib.sha256(encode(body.model_dump(mode="json")).encode()).hexdigest()
    prior = conn.execute(
        _message_select(conn, access)
        + " WHERE m.thread_id=? AND m.author_id=? AND m.request_key=?",
        (thread_id, member_id, key),
    ).fetchone()
    if prior:
        if (
            question is not None
            and prior["task_id"] is None
            and prior["id"] == question["answer_id"]
        ):
            # Before replies inherited the question's task, full-chat retries hashed a null task.
            legacy = body.model_dump(mode="json") | {"task_id": None}
            digest = hashlib.sha256(encode(legacy).encode()).hexdigest()
        if prior["request_hash"] != digest or prior["sequence"] <= access.floor:
            raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        return _public(conn, prior, access)

    if (
        private
        and conn.execute("PRAGMA user_version").fetchone()[0] >= 43
        and conn.execute(
            "SELECT 1 FROM privacy_revocations WHERE kind='message' AND target=?",
            (private_request_id(thread_id, key),),
        ).fetchone()
    ):
        raise DomainError("idempotency_conflict", "Обновите историю и используйте новый ключ.")
    now = datetime.now(UTC)
    cutoff = (now - timedelta(seconds=RATE_WINDOW)).isoformat()
    recent = conn.execute(
        """SELECT count(*) FROM chat_messages WHERE thread_id=? AND author_id=? AND created_at>?""",
        (thread_id, member_id, cutoff),
    ).fetchone()[0]
    if recent >= RATE_LIMIT:
        raise DomainError(
            "chat_rate_limited",
            "Слишком много сообщений. Повторите позже.",
            429,
            retry_after=RATE_WINDOW,
        )
    sequence = next_sequence(conn, access)
    message = participant_message(
        body,
        thread=access.thread,
        author=access.member,
        message_id=uuid4(),
        sequence=sequence,
        created_at=now,
        task=task,
        parent=parent,
    )
    conn.execute(
        """INSERT INTO chat_messages
           (id,project_id,thread_id,sequence,author_kind,author_id,created_at,body,
            task_id,reply_to,history_key,request_key,request_hash)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            str(message.id),
            project,
            thread_id,
            message.sequence,
            message.author_kind,
            member_id,
            message.created_at.isoformat(),
            message.body,
            str(message.task_id) if task else None,
            str(message.reply_to) if parent else None,
            uuid4().hex,
            key,
            digest,
        ),
    )
    if question is not None:
        hako_mini.record_reply(conn, access, question, str(message.id), now)
    sync_publish.publish(
        conn,
        project,
        sync_publish.personal(member_id) if private else "team",
        "chat_changed",
        None,
        None,
        None,
        str(uuid4()),
        message.created_at.isoformat(),
    )
    return _public(
        conn,
        conn.execute(
            _message_select(conn, access) + " WHERE m.id=?", (str(message.id),)
        ).fetchone(),
        access,
    )
