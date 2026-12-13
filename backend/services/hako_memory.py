"""Private memory consent, evidence verification and bounded prompt projection."""

import hashlib
import re
import unicodedata
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import UUID, uuid4

from backend.ai.hako_conversation import Member, SourceRef, Thread
from backend.ai.hako_memory import (
    ConsentState,
    Knowledge,
    KnowledgeArea,
    KnowledgeKind,
    PersonalMemory,
    Provenance,
    Retention,
    restricted_memory_text,
)
from backend.database.store import encode
from backend.services import sync_publish
from backend.services.errors import DomainError, not_found

_TEMPORARY = re.compile(
    r"(?i)\b(?:сегодня|сейчас|временно|на этой неделе|пока|одноразов\w*|"
    r"квот\w*|лимит\w*|исчерпа\w*|на эту задачу|для этой задачи|разово|"
    r"currently|today|temporar\w*|this week|this time|for this task|tonight|quota|rate limit)\b"
)
_DECLARATIONS = {
    "skill_claim": re.compile(
        r"(?i)^(?:я )?(?:умею|владею|знаю|работаю с|пишу на|пользуюсь)\s|"
        r"^I (?:can|know|am proficient in|have experience with)\s"
    ),
    "preference": re.compile(
        r"(?i)^(?:я )?(?:(?:обычно|как правило) )?"
        r"(?:предпочитаю|люблю|мне удобнее|мне подходит)\s|"
        r"^I (?:(?:usually|generally) )?(?:prefer|like)\s|^I find .+ easier\b"
    ),
    "stable_constraint": re.compile(
        r"(?i)^(?:мне (?:всегда )?(?:нужн[оаы]?|требуется)|я не могу|"
        r"I (?:always )?(?:need|require|cannot|can't))\s"
    ),
}
_PREFERENCE_PREFIX = re.compile(
    r"^(?:i (?:(?:usually|generally) )?prefer|"
    r"(?:я )?(?:(?:обычно|как правило) )?предпочитаю) "
)
_WORDS = re.compile(r"[^\W\d_]{3,}|[a-z][a-z0-9+#.-]{1,}", re.IGNORECASE)
_STOP = frozenset(
    "это как для или что мне меня мой моя мои при про the and for with use you your".split()
)
_DECISIONS = {
    "accept": ConsentState.CONSENTED,
    "refuse": ConsentState.REFUSED,
    "defer": ConsentState.DEFERRED,
    "revoke": ConsentState.DELETED,
    "exclude": ConsentState.DELETED,
}
_MAX_CONTEXT_ITEMS = 4
_REDACTED = "[содержание удалено]"
_RETIRED = {"deleted", "superseded", "refused"}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _content_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = " ".join(normalized.strip(" .,!?:;…").split())
    return _digest(_PREFERENCE_PREFIX.sub("prefer ", normalized))


def _quoted_statement(text: str, quote: str) -> bool:
    # Preserve the surrounding clause so a substring cannot drop its qualification.
    for match in re.finditer(re.escape(quote), text):
        before, after = text[: match.start()].rstrip(" \t"), text[match.end() :].lstrip(" \t")
        if quote.endswith("?") or after.startswith("?"):
            continue
        if (not before or before[-1] in ".!?\n") and (
            not after or after[0] in ".!?\n" or quote[-1] in ".!?\n"
        ):
            return True
    return False


def _terms(text: str) -> set[str]:
    return set(_WORDS.findall(text.casefold())) - _STOP


def _domain(row: Row, member: Member) -> PersonalMemory:
    knowledge = Knowledge(
        Thread.private(member.project_id, member.membership_id),
        KnowledgeArea.PERSONAL,
        KnowledgeKind(row["knowledge_kind"]),
        Provenance(
            SourceRef(member.project_id, UUID(row["source_id"]), row["source_version"]),
            datetime.fromisoformat(row["recorded_at"]),
            member.membership_id,
        ),
        row["body"],
    )
    return PersonalMemory(
        UUID(row["id"]),
        row["version"],
        knowledge,
        Retention.STABLE_PERSONAL,
        ConsentState(row["state"]),
        datetime.fromisoformat(row["decision_at"]) if row["decision_at"] else None,
    )


def owner(conn: Connection, project: str, actor: str) -> Member:
    from backend.services import conversations

    return conversations._spaces(conn, project, actor)[1].member


def _scope(member: Member) -> tuple[str, str]:
    return str(member.project_id), str(member.membership_id)


def _publish(conn: Connection, member: Member, at: str) -> None:
    project, membership = _scope(member)
    sync_publish.publish(
        conn,
        project,
        sync_publish.personal(membership),
        "memory_changed",
        None,
        None,
        None,
        str(uuid4()),
        at,
    )


def propose(
    conn: Connection, member: Member, thread: str, source_id: str, candidate: dict | None
) -> None:
    if candidate is None:
        return
    project, membership = _scope(member)
    source = conn.execute(
        """SELECT m.body,m.sequence,m.created_at FROM chat_messages m
           JOIN chat_threads t ON t.id=m.thread_id AND t.project_id=m.project_id
           JOIN chat_admissions a ON a.membership_id=t.owner_id
           WHERE m.id=? AND m.thread_id=? AND m.project_id=? AND t.kind='private'
             AND t.owner_id=? AND m.author_id=t.owner_id AND m.author_kind='participant'
             AND m.sequence>a.private_floor""",
        (source_id, thread, project, membership),
    ).fetchone()
    body = candidate["quote"]
    if (
        source is None
        or candidate["source"] != "current_message"
        or not _quoted_statement(source["body"], body)
        or not _DECLARATIONS[candidate["category"]].search(body)
        or _TEMPORARY.search(source["body"])
        or restricted_memory_text(source["body"])
    ):
        return
    known = conn.execute(
        """SELECT 1 FROM hako_memory_revisions
           WHERE project_id=? AND member_id=? AND content_key=?""",
        (project, membership, _content_key(body)),
    ).fetchone()
    if known is not None:
        return
    source_at = source["created_at"]
    try:
        memory = PersonalMemory(
            uuid4(),
            1,
            Knowledge(
                Thread.private(member.project_id, member.membership_id),
                KnowledgeArea.PERSONAL,
                KnowledgeKind.CLAIM,
                Provenance(
                    SourceRef(member.project_id, UUID(source_id), source["sequence"]),
                    datetime.fromisoformat(source_at),
                    member.membership_id,
                ),
                body,
            ),
            Retention.STABLE_PERSONAL,
        )
    except ValueError:
        return
    _insert(conn, member, memory, thread, source_at, candidate["category"], "dialogue_excerpt")
    _publish(conn, member, sync_publish.stamp())


def _insert(
    conn: Connection,
    member: Member,
    memory: PersonalMemory,
    thread: str,
    source_at: str,
    category: str,
    origin: str,
) -> None:
    knowledge = memory.knowledge
    provenance = knowledge.provenance
    conn.execute(
        """INSERT INTO hako_memory_revisions
           (id,version,project_id,member_id,thread_id,source_id,source_version,source_at,
            recorded_at,body,category,knowledge_kind,origin,content_key,state)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            str(memory.id),
            memory.version,
            *_scope(member),
            thread,
            str(provenance.source.object_id),
            provenance.source.version,
            source_at,
            provenance.recorded_at.isoformat(),
            knowledge.text,
            category,
            knowledge.kind,
            origin,
            _content_key(knowledge.text),
            memory.state,
        ),
    )


def projection(conn: Connection, member: Member, request: str, floor: int) -> list[dict]:
    terms = _terms(request)
    if not terms:
        return []
    matches = []
    for row in conn.execute(
        """SELECT * FROM hako_memory_revisions
           WHERE project_id=? AND member_id=? AND state='consented' AND source_version>?""",
        (*_scope(member), floor),
    ):
        memory = _domain(row, member)
        knowledge = memory.durable_for(member)
        overlap = len(terms & _terms(knowledge.text))
        if overlap:
            matches.append((overlap, row["recorded_at"], str(memory.id), row, knowledge))
    matches.sort(key=lambda match: match[:3], reverse=True)
    return [
        {
            "id": row["id"],
            "version": row["version"],
            "category": row["category"],
            "kind": knowledge.kind,
            "body": knowledge.text,
        }
        for _, _, _, row, knowledge in matches[:_MAX_CONTEXT_ITEMS]
    ]


def _view(row: Row) -> dict:
    return {
        "id": row["id"],
        "version": row["version"],
        "state_version": row["state_version"],
        "state": row["state"],
        "category": row["category"],
        "kind": row["knowledge_kind"],
        "body": _REDACTED if row["state"] in _RETIRED else row["body"],
        "historical": row["state"] in {"deleted", "superseded"},
        "origin": row["origin"],
        "source_id": row["source_id"],
        "source_author_id": row["member_id"],
        "source_version": row["source_version"],
        "source_at": row["source_at"],
        "recorded_at": row["recorded_at"],
        "decided_at": row["decision_at"],
    }


def listing(
    conn: Connection, member: Member, limit: int, offset: int, memory_id: str | None = None
) -> list[dict]:
    conn.row_factory = Row
    rows = conn.execute(
        """SELECT * FROM hako_memory_revisions WHERE project_id=? AND member_id=?
           AND ((? IS NULL AND state<>'superseded') OR id=?)
           ORDER BY recorded_at DESC,id,version DESC LIMIT ? OFFSET ?""",
        (*_scope(member), memory_id, memory_id, limit, offset),
    ).fetchall()
    if memory_id is not None and not rows and offset == 0:
        raise not_found("Сведение")
    return [_view(row) for row in rows]


def _head(conn: Connection, member: Member, memory_id: str) -> Row:
    row = conn.execute(
        """SELECT * FROM hako_memory_revisions WHERE project_id=? AND member_id=?
           AND id=? AND state<>'superseded'""",
        (*_scope(member), memory_id),
    ).fetchone()
    if row is None:
        raise not_found("Сведение")
    return row


def decision(conn: Connection, member: Member, memory_id: str, key: str, data: dict) -> dict:
    conn.row_factory = Row
    row = _head(conn, member, memory_id)
    request_digest = _digest(encode([memory_id, data]))
    receipt = conn.execute(
        """SELECT request_digest FROM hako_memory_decisions
           WHERE project_id=? AND member_id=? AND request_key=?""",
        (*_scope(member), key),
    ).fetchone()
    if receipt is not None:
        if receipt["request_digest"] != request_digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        return _view(row)
    if (row["version"], row["state_version"]) != (data["version"], data["expected_state_version"]):
        raise DomainError("version_conflict", "Обновите версию сведения.")
    memory = _domain(row, member)
    action = data["action"]
    at = datetime.now(UTC)
    replacement = None
    if action == "correct":
        body = data["body"]
        if (
            body.endswith("?")
            or _TEMPORARY.search(body)
            or _content_key(body) == row["content_key"]
        ):
            raise DomainError("memory_ineligible", "Укажите изменённое устойчивое сведение.", 422)
        corrected = Knowledge(
            memory.knowledge.scope,
            KnowledgeArea.PERSONAL,
            KnowledgeKind.CLAIM,
            Provenance(memory.knowledge.provenance.source, at, member.membership_id),
            body,
        )
        try:
            updated, replacement = memory.revise(member, memory.target, corrected, at)
        except ValueError:
            raise DomainError(
                "memory_ineligible", "Исправление недоступно для сведения.", 422
            ) from None
    else:
        if action == "revoke" and memory.state is not ConsentState.CONSENTED:
            raise DomainError("invalid_transition", "Нет действующего согласия.")
        try:
            updated = memory.decide(member, memory.target, _DECISIONS[action], at)
        except ValueError:
            raise DomainError(
                "invalid_transition", "Действие недоступно для этого состояния."
            ) from None
    changed = conn.execute(
        """UPDATE hako_memory_revisions SET state=?,decision_at=?,state_version=state_version+1
           WHERE project_id=? AND member_id=? AND id=? AND version=? AND state_version=?""",
        (
            updated.state,
            at.isoformat(),
            *_scope(member),
            memory_id,
            row["version"],
            row["state_version"],
        ),
    )
    if changed.rowcount != 1:
        raise DomainError("version_conflict", "Обновите версию сведения.")
    if updated.state in _RETIRED:
        clear_retired_text(conn, memory_id)
    if replacement is not None:
        _insert(
            conn,
            member,
            replacement,
            row["thread_id"],
            row["source_at"],
            row["category"],
            "owner_correction",
        )
    conn.execute(
        """INSERT INTO hako_memory_decisions
           (project_id,member_id,request_key,request_digest,memory_id,version,action,decided_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (*_scope(member), key, request_digest, memory_id, row["version"], action, at.isoformat()),
    )
    _publish(conn, member, at.isoformat())
    return _view(_head(conn, member, memory_id))


def clear_retired_text(conn: Connection, memory_id: str | None = None) -> int:
    """Keep provenance and the duplicate suppression key, not a second copy of the text."""
    return conn.execute(
        """UPDATE hako_memory_revisions SET body=?
           WHERE state IN ('deleted','superseded','refused') AND body<>?
           AND (? IS NULL OR id=?)""",
        (_REDACTED, _REDACTED, memory_id, memory_id),
    ).rowcount


def history_basis(
    conn: Connection, member: Member, message: Row, floor: int
) -> set[tuple[str, int]] | None:
    """Return authorized memory versions inherited through this history entry."""
    project, membership = _scope(member)
    blocked = conn.execute(
        """SELECT 1 FROM hako_memory_revisions
           WHERE project_id=? AND member_id=? AND state IN ('deleted','superseded')
             AND source_id IN (?,?)
           LIMIT 1""",
        (project, membership, message["id"], message["reply_to"]),
    ).fetchone()
    if blocked:
        return None
    if message["author_kind"] != "hako":
        return set()
    rows = conn.execute(
        """SELECT json_extract(ref.value,'$[0]') AS memory_id,
                  json_extract(ref.value,'$[1]') AS version, r.state, r.source_version
           FROM chat_answer_jobs l
           JOIN ai_jobs j ON j.id=l.job_id
           JOIN json_each(j.input) basis
             ON basis.key IN ('memory_refs','history_memory_refs')
           JOIN json_each(basis.value) ref
           LEFT JOIN hako_memory_revisions r
             ON r.id=json_extract(ref.value,'$[0]') AND r.version=json_extract(ref.value,'$[1]')
            AND r.project_id=l.project_id AND r.member_id=l.member_id
           WHERE l.response_id=? AND l.project_id=? AND l.member_id=?""",
        (message["id"], project, membership),
    ).fetchall()
    if any(row["state"] != "consented" or row["source_version"] <= floor for row in rows):
        return None
    return {(row["memory_id"], row["version"]) for row in rows}
