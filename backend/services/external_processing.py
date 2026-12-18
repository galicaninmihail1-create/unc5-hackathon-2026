"""Local consent records and a live, positive validation seam for a future transport."""

import base64
import binascii
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, replace
from html import unescape
from sqlite3 import Connection, Row
from time import time
from unicodedata import category, normalize
from urllib.parse import unquote

from backend.ai.case_analysis import make_context
from backend.ai.hako_context import check_material
from backend.database.store import encode
from backend.services import governance_policy
from backend.services.auth import unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found

CURRENT_POLICY = 1
NOTICE = (
    "GigaChat — внешний обработчик. Этот выбор относится к анализу выбранного "
    "проектного кейса и не разрешает передачу личных или конфиденциальных данных. "
    "Отказ и отзыв сохраняют ручной режим. Уже переданные материалы нельзя отозвать "
    "с сервера HAKAI. Внешняя отправка остаётся отключённой."
)


DIALOGUE_NOTICE = (
    "GigaChat может получить отдельно разрешённый текст одного сообщения для ответа. "
    "Личная история, память, вложения, чужие сообщения и конфиденциальные данные не "
    "входят в этот допуск. Сам факт чтения или публикации в чате не даёт разрешения. "
    "Внешняя отправка отключена."
)
DIALOGUE_PURPOSE = ["gigachat", "conversation"]

PROJECTION_NOTICE = (
    "GigaChat — внешний обработчик. Проект отдельно подтверждает права на рабочие материалы "
    "для выбранной цели. Каждый автор явно разрешает свои выбранные фрагменты на указанный "
    "срок для одного задания, включая одну попытку исправления того же запроса. Подтверждение "
    "чтения, работа в команде и личная память этих прав не дают. Не разрешайте конфиденциальные "
    "материалы, секреты и чужие личные данные. Отказ и отзыв сохраняют ручную работу. "
    "Уже переданное невозможно вернуть. Реальная отправка отключена."
)
PURPOSES = {
    "role_suggestion": "Предварительные роли по выбранным навыкам и требованиям.",
    "concept_generation": "Варианты концепции по требованиям и рабочим ролям.",
    "role_refinement": "Уточнение распределения ролей по выбранной концепции.",
    "plan_generation": "План по паспорту, ролям, доступности и срокам.",
    "result_review": "Критическая проверка отчёта и разрешённых текстовых доказательств.",
    "conversation": "Ответ на конкретное сообщение с отдельно согласованными фрагментами.",
}

# Check decoded values before composing a provider prompt. Never include a match in errors.
_SENSITIVE = re.compile(
    r"(?i)(?:\bconfidential\b|конфиденциал\w*|чувствительные данные|для служебного пользования"
    r"|не (?:передавать|отправлять) (?:внешн\w*|провайдеру|ии)|\[private\]"
    r"|(?:ии|gigachat|ai|внешн\w* обработк\w*|передач\w* данн\w*)"
    r"\s+(?:запрещ\w*|недопустим\w*|forbidden|prohibited)"
    r"|(?:запрещ\w*|нельзя|no|do not use)\s+(?:использовать\s+)?"
    r"(?:внешн\w* )?(?:ии\b|ai\b|gigachat)"
    r"|(?:do not|never|must not|cannot) (?:share|send|upload|forward|disclose)"
    r".{0,55}\b(?:external|provider|cloud|ai|gigachat|third.party)\b"
    r"|(?:not for|no|prohibit(?:ed)?) "
    r"(?:external (?:use|processing|transfer|sharing|ai)|third.party use)"
    r"|(?:не (?:разрешено|допускается)|запрет на) "
    r"(?:использование )?(?:внешн\w* )?(?:ии|ai|gigachat)"
    r"|(?:password|пароль|passphrase|секретный ключ|токен|session[_ -]?id)\s*(?:[—–]|->)\s*\S+"
    r"|(?:set-cookie|cookies?|session[_ -]?(?:id|key)|private[_ -]?key|client[_ -]?secret"
    r"|access[_ -]?token|api[_ -]?key|credentials?|authorization|password|token|пароль|токен"
    r"|cvv2?|cvc2?|iban|номер (?:сч[её]та|карты|паспорта)|снилс|телефон|phone|паспорт)"
    r"""[\s"']*[:=]|(?:auth|key|sig|signature|secret|pass|pwd|code)=[^\s&]+"""
    r"|(?:[a-z][a-z0-9+.-]{0,20}://)[^/\s]+@|[\w.+-]{1,64}@[\w-]{1,64}\.[\w.-]+"
    r"|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"
    r"|(?:gh[pousr]_|github_pat_|sk-[a-z_-]*|xox[baprs]-)[a-z0-9_-]{16,}"
    r"|(?<![\w-])(?:\d[ .-]?){12,18}\d(?![\w-])"
    r"|\+\d{1,3}[\s(-]*\d{2,4}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}\b"
    r"|(?:BEGIN|END)[ -]+(?:[A-Z]+[ -]+)*PRIVATE[ -]+KEY"
    r"|data:[\w.+/-]+;base64,|(?:[A-Za-z0-9+/]{120,}={0,2}))"
)


_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2}))")
_ENCODED = re.compile(r"(?<![\w+/-])[a-zA-Z0-9+/_-]{12,119}={0,2}(?![\w+/-])")


def _restricted() -> DomainError:
    return DomainError("ai_context_restricted", "Материалы требуют ручной проверки.", 422)


def _check_outbound(text: str, *, encoded: bool = True) -> None:
    """Inspect bounded textual representations. Never rewrite the approved bytes."""
    if not isinstance(text, str):
        raise _restricted()
    for _ in range(3):
        value = "".join(c for c in normalize("NFKC", text) if category(c) != "Cf")
        check_material(value)
        if _SENSITIVE.search(value) or any(
            category(c) in {"Cc", "Cs"} and c not in "\t\r\n" for c in value
        ):
            raise _restricted()
        if encoded:
            for match in _ENCODED.finditer(value):
                fragment = match.group()
                try:
                    decoded = base64.b64decode(
                        fragment + "=" * (-len(fragment) % 4), altchars=b"-_", validate=True
                    ).decode("utf-8")
                except (ValueError, binascii.Error):
                    continue
                _check_outbound(decoded, encoded=False)
        decoded = _ESCAPE.sub(
            lambda m: chr(int(m.group(1) or m.group(2), 16)), unescape(unquote(value))
        )
        if decoded == value:
            return
        text = decoded
    raise _restricted()


def check_projection(value: object) -> None:
    """Inspect JSON keys too. Never silently accept a binary or unsupported type."""
    if isinstance(value, str):
        _check_outbound(value)
    elif isinstance(value, dict):
        for key, part in value.items():
            if not isinstance(key, str):
                raise _restricted()
            _check_outbound(key + ":")
            check_projection(part)
    elif isinstance(value, list):
        for part in value:
            check_projection(part)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            raise _restricted()
        _check_outbound(str(value))
    elif value is not None and not isinstance(value, bool):
        raise _restricted()


@dataclass(frozen=True)
class TransferEvidence:
    project_id: str
    actor_id: str
    case_version_id: str | None
    provider: str
    category: str
    policy_version: int
    projection_digest: str
    consent_versions: tuple[int, ...]
    operation: str = "case_analysis"
    message_id: str | None = None
    audience_digest: str | None = None
    consent_refs: tuple[tuple[str, str, int], ...] = ()
    valid_until: int | None = None
    policy_digest: str | None = None


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _case(conn, project, source_id):
    return conn.execute(
        """SELECT id,author_id,extraction FROM case_versions
           WHERE project_id=? AND id=?""",
        (project, source_id),
    ).fetchone()


def _projection(project, case):
    contents = json.loads(case[2])
    if contents["status"] != "ready" or contents.get("unreadable_pages"):
        raise DomainError("external_source_unavailable", "Источник требует проверки.")
    source = {"id": case[0], "text": contents["text"], "unreadable_pages": []}
    text = make_context(project, source)
    _check_outbound(source["text"])
    return _digest(text)


def _authority(conn, project, now):
    from backend.database.hako import authority_version
    from backend.services.launch import event_data

    state = governance_policy.read(conn, project, now)
    return [
        state.mode,
        state.version,
        state.leader,
        state.coordinator,
        authority_version(conn, project),
        _digest(encode(event_data(conn, project).get("constraints"))),
    ]


def _consent(conn, project, scope, subject):
    return conn.execute(
        """SELECT c.actor_id,c.membership_id,c.epoch,c.policy_version,c.version,c.allowed,
                  c.evidence,c.recorded_at,m.state,m.role,coalesce(e.version,0)
           FROM external_processing_consents c
           JOIN project_memberships m ON m.id=c.membership_id AND m.project_id=c.project_id
                AND m.user_id=c.actor_id
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE c.project_id=? AND c.scope=? AND c.subject_id=?""",
        (project, scope, subject),
    ).fetchone()


def _live(consent):
    return bool(
        consent
        and consent[3] == CURRENT_POLICY
        and consent[8] == "active"
        and consent[2] == consent[10]
    )


def _view(scope, source, consent, evidence):
    status = "missing"
    if consent:
        if _live(consent) and json.loads(consent[6]) == evidence:
            status = "allowed" if consent[5] else "refused"
        else:
            status = "stale"
    return {
        "scope": scope,
        "source_id": source,
        "status": status,
        "policy_version": CURRENT_POLICY,
        "version": consent[4] if consent else 0,
        "recorded_at": consent[7] if consent else None,
    }


def _store(conn, project, scope, subject, actor, identity, body, evidence, now):
    if body.policy_version != CURRENT_POLICY:
        raise DomainError("external_policy_changed", "Прочитайте актуальные условия.", 409)
    current = _consent(conn, project, scope, subject)
    if body.expected_version != (current[4] if current else 0):
        raise DomainError("version_conflict", "Разрешение изменилось.")
    member, _, epoch = identity
    payload = (
        project,
        scope,
        subject,
        actor,
        member,
        epoch,
        CURRENT_POLICY,
        body.expected_version + 1,
        int(body.allow),
        encode(evidence),
        now,
    )
    conn.execute(
        """INSERT INTO external_processing_consents VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(project_id,scope,subject_id) DO UPDATE SET actor_id=excluded.actor_id,
               membership_id=excluded.membership_id,epoch=excluded.epoch,
               policy_version=excluded.policy_version,version=excluded.version,
               allowed=excluded.allowed,evidence=excluded.evidence,recorded_at=excluded.recorded_at""",
        payload,
    )
    if current and conn.execute("PRAGMA user_version").fetchone()[0] >= 42:
        invalidate(conn, project, scope, subject, now)
    return body.expected_version + 1


def set_project_permissions(conn, project, actor, body, now, *, dialogue=False):
    identity = governance_policy.identity(conn, project, actor)
    if operation := getattr(body, "operation", None):
        return _store(
            conn,
            project,
            "operation_project",
            operation,
            actor,
            identity,
            body,
            _purpose_proof(conn, project, operation, now=now),
            now,
        )
    return _store(
        conn,
        project,
        "dialogue_project" if dialogue else "project",
        project,
        actor,
        identity,
        body,
        _project_evidence(conn, project, now, dialogue),
        now,
    )


def audience_revision(conn, project, versions):
    """Keep admission epochs after departures so a previous roster cannot be replayed."""
    if versions.get("thread_id") and not versions.get("team_basis"):
        # Private chats have a single epoch. Group periods are unique and never reused.
        return None
    team_only = bool(versions.get("team_basis"))
    revisions = conn.execute(
        """SELECT m.id,coalesce(e.version,0) FROM project_memberships m
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           LEFT JOIN chat_admissions a ON a.membership_id=m.id
           WHERE m.project_id=? AND (a.membership_id IS NOT NULL OR
              (?=0 AND (m.state='active' OR m.id IN (
                SELECT json_extract(details,'$.member_id') FROM membership_events
                WHERE project_id=? AND kind='membership_approved'))))
           ORDER BY m.id""",
        (project, team_only, project),
    )
    return _digest(encode([list(entry) for entry in revisions]))


def _case_audience(conn, project):
    from backend.services.external_projection import roster

    return _digest(encode([roster(conn, project), audience_revision(conn, project, {})]))


def _own_scope(conn, project, actor, source_id, *, allow):
    if source_id is None:
        return "personal", actor, []
    case = _case(conn, project, source_id)
    if case is None or case[1] != actor:
        raise not_found("Источник")
    if allow:
        evidence = [_projection(project, case), _case_audience(conn, project)]
    else:
        try:
            evidence = [_projection(project, case), _case_audience(conn, project)]
        except DomainError:
            evidence = []
    return "case_source", source_id, evidence


def view(conn, project, actor, token, source_id=None):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    governance_policy.identity(conn, project, actor)
    scope, subject, evidence = _own_scope(conn, project, actor, source_id, allow=False)
    return _view(scope, source_id, _consent(conn, project, scope, subject), evidence)


def change(conn, project, actor, token, key, body, source_id=None):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    identity = governance_policy.identity(conn, project, actor)
    scope, subject, evidence = _own_scope(conn, project, actor, source_id, allow=body.allow)
    return _change_scope(
        conn, project, scope, subject, actor, identity, key, body, evidence, source_id
    )


def _change_scope(conn, project, scope, subject, actor, identity, key, body, evidence, source):
    digest = _digest(encode([scope, subject, body.model_dump(mode="json")]))
    previous = conn.execute(
        "SELECT digest FROM external_processing_requests "
        "WHERE project_id=? AND actor_id=? AND key=?",
        (project, actor, key),
    ).fetchone()
    if previous:
        if previous[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другой операцией.")
    else:
        _store(conn, project, scope, subject, actor, identity, body, evidence, int(time()))
        conn.execute(
            "INSERT INTO external_processing_requests VALUES (?,?,?,?)",
            (project, actor, key, digest),
        )
    return _view(scope, source, _consent(conn, project, scope, subject), evidence)


def revoke_project(conn, project, actor, token, key, body, *, dialogue=False):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    identity = governance_policy.identity(conn, project, actor)
    now = int(time())
    scope = "dialogue_project" if dialogue else "project"
    consent = _consent(conn, project, scope, project)
    state = governance_policy.read(conn, project, now)
    if body.allow or (actor != state.owner and (consent is None or consent[0] != actor)):
        raise DomainError("external_consent_forbidden", "Недоступное действие.", 403)
    return _change_scope(
        conn,
        project,
        scope,
        project,
        actor,
        identity,
        key,
        body,
        _project_evidence(conn, project, now, dialogue),
        None,
    )


def project_view(conn, project, actor, token, *, dialogue=False):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    governance_policy.identity(conn, project, actor)
    now = int(time())
    scope = "dialogue_project" if dialogue else "project"
    return _view(
        scope,
        None,
        _consent(conn, project, scope, project),
        _project_evidence(conn, project, now, dialogue),
    )


def _purpose_proof(conn, project, operation, *, now=None):
    signature = _digest(encode([PROJECTION_NOTICE, PURPOSES[operation], CURRENT_POLICY]))
    basis = ["gigachat", operation, signature]
    return [*basis, _authority(conn, project, now)] if now is not None else basis


def purpose(conn, project, actor, token, operation, *, project_scope=False, key=None, body=None):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    identity = governance_policy.identity(conn, project, actor)
    scope, subject = (
        ("operation_project", operation)
        if project_scope
        else ("operation_personal", f"{operation}:{actor}")
    )
    now = int(time())
    proof = _purpose_proof(conn, project, operation, now=now if project_scope else None)
    current = _consent(conn, project, scope, subject)
    if body is not None:
        if project_scope and (
            body.allow
            or (
                actor != governance_policy.read(conn, project, now).owner
                and (not current or current[0] != actor)
            )
        ):
            raise DomainError("external_consent_forbidden", "Недоступное действие.", 403)
        view = _change_scope(conn, project, scope, subject, actor, identity, key, body, proof, None)
    else:
        view = _view(scope, None, current, proof)
    return purpose_view(operation, view)


def purpose_view(operation, view):
    view.pop("source_id", None)
    return {
        **view,
        "operation": operation,
        "information": PROJECTION_NOTICE + " " + PURPOSES[operation],
    }


def _project_evidence(conn, project, now, dialogue):
    authority = _authority(conn, project, now)
    return [*DIALOGUE_PURPOSE, authority] if dialogue else authority


def _dialogue_projection(conn, project, actor, source_id, thread_id=None):
    from backend.services import hako_dialogue

    row = conn.execute(
        """SELECT m.thread_id,t.kind FROM chat_messages m JOIN chat_threads t
             ON t.id=m.thread_id AND t.project_id=m.project_id
           JOIN project_memberships author ON author.id=m.author_id
           WHERE m.project_id=? AND m.id=? AND m.author_kind='participant' AND author.user_id=?""",
        (project, source_id, actor),
    ).fetchone()
    if row is None or (thread_id is not None and thread_id != row[0]):
        raise not_found("Источник")
    versions, text = hako_dialogue.project_context(conn, project, actor, row[0], source_id)
    material = json.loads(text)
    keys = {"request", "history", "history_truncated", "task"}
    if (
        material.keys() - (keys | {"memory"})
        or material["history"]
        or material["history_truncated"]
        or material["task"]
        or material.get("memory")
    ):
        raise DomainError(
            "external_source_unavailable", "Для допуска требуется отдельное сообщение без истории."
        )
    _check_outbound(material["request"])
    category = "personal" if row[1] == "private" else "ordinary_project"
    audience = versions.get("team_basis", {}).get("audience_digest")
    if audience:
        audience = _digest(encode([audience, audience_revision(conn, project, versions)]))
    projection = [*DIALOGUE_PURPOSE, category, row[0], versions["epoch"], audience, _digest(text)]
    return projection


def dialogue_consent(conn, project, actor, token, source=None, *, key=None, body=None):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    identity = governance_policy.identity(conn, project, actor)
    scope, subject = ("message_source", source) if source else ("dialogue_personal", actor)
    current = _consent(conn, project, scope, subject)
    projection = DIALOGUE_PURPOSE
    if source:
        try:
            projection = _dialogue_projection(conn, project, actor, source)
        except DomainError:
            if (body is not None and body.allow) or not current or current[0] != actor:
                raise
            # A previously allowed source can always be revoked by its author.
            projection = []
    if body is None:
        return _view(scope, source, current, projection)
    return _change_scope(
        conn, project, scope, subject, actor, identity, key, body, projection, source
    )


def _dialogue_evidence(conn, prepared, now):
    if prepared.dialogue_source is None:
        return None
    thread, source = prepared.dialogue_source
    project, actor = prepared.project_id, prepared.actor_id
    personal = _consent(conn, project, "dialogue_personal", actor)
    project_consent = _consent(conn, project, "dialogue_project", project)
    source_consent = _consent(conn, project, "message_source", source)
    if not all(_live(row) and row[5] for row in (personal, project_consent, source_consent)):
        return None
    if personal[0] != actor or source_consent[0] != actor:
        return None
    proof = _dialogue_projection(conn, project, actor, source, thread)
    if (
        json.loads(personal[6]) != DIALOGUE_PURPOSE
        or json.loads(project_consent[6]) != _project_evidence(conn, project, now, True)
        or json.loads(source_consent[6]) != proof
        or _digest(prepared.text) != proof[-1]
    ):
        return None
    return TransferEvidence(
        project,
        actor,
        None,
        "gigachat",
        proof[2],
        CURRENT_POLICY,
        proof[-1],
        (personal[4], project_consent[4], source_consent[4]),
        operation="conversation",
        message_id=source,
        audience_digest=proof[-2],
    )


def _legacy_evidence(conn, prepared, *, now=None) -> TransferEvidence | None:
    """Check separately versioned consent for the exact prepared projection."""
    if prepared.operation == "conversation":
        try:
            return _dialogue_evidence(conn, prepared, int(time()) if now is None else now)
        except (DomainError, KeyError, TypeError, ValueError):
            return None
    if prepared.operation != "case_analysis":
        return None
    try:
        project, actor = prepared.project_id, prepared.actor_id
        governance_policy.identity(conn, project, actor)
        source = json.loads(prepared.text)
        if source["project_id"] != project or source["operation"] != prepared.operation:
            return None
        case_id = source["case_version_id"]
        case = _case(conn, project, case_id)
        if case is None:
            return None
        authority = _authority(conn, project, int(time()) if now is None else now)
        personal = _consent(conn, project, "personal", actor)
        project_consent = _consent(conn, project, "project", project)
        source_consent = _consent(conn, project, "case_source", case_id)
        if not all(_live(row) and row[5] for row in (personal, project_consent, source_consent)):
            return None
        if personal[0] != actor or source_consent[0] != case[1]:
            return None
        digest = _projection(project, case)
        if (
            json.loads(personal[6]) != []
            or json.loads(project_consent[6]) != authority
            or json.loads(source_consent[6]) != [digest, _case_audience(conn, project)]
        ):
            return None
        if _digest(prepared.text) != digest:
            return None
    except (DomainError, KeyError, TypeError, ValueError):
        return None
    return TransferEvidence(
        project,
        actor,
        case_id,
        "gigachat",
        "ordinary_project",
        CURRENT_POLICY,
        digest,
        (personal[4], project_consent[4], source_consent[4]),
    )


def seal(grant):
    return _digest(encode(asdict(grant)))


def _for_job(conn, prepared, now):
    from backend.database.defense import project_archived
    from backend.services import external_projection
    from backend.services.hako_jobs import JobService, _operation_input

    project, actor = prepared.project_id, prepared.actor_id
    row = JobService._get(conn, prepared.job_id, project)
    if not row or (
        row["state"] != "running"
        or row["attempt_token"] != prepared.token
        or row["lease_until"] <= prepared.clock()
        or row["actor_id"] != actor
        or row["operation"] != prepared.operation
        or project_archived(conn, project)
        or JobService._dialogue_source(row) != prepared.dialogue_source
    ):
        return None
    from backend.services.launch import event_data

    _check_outbound(event_data(conn, project).get("constraints", ""))
    _, role, _ = governance_policy.identity(conn, project, actor)
    if prepared.operation != "conversation" and role != "teamlead":
        return None
    versions = json.loads(row["input"])
    if "mentor_overview" in versions:
        return None
    if prepared.operation == "conversation":
        from backend.services.hako_jobs import _dialogue_projection, _group_period

        current, _ = _dialogue_projection(
            conn,
            project,
            actor,
            versions["thread_id"],
            versions["source_id"],
            versions.get("guide"),
            _group_period(versions),
            requested_at=row["created_at"],
        )
    elif prepared.operation == "result_review":
        from backend.services.critical_review import input_for

        current, _ = input_for(conn, project, versions["result_id"], actor)
    else:
        current = _operation_input(conn, project, prepared.operation)
    if current != {k: v for k, v in versions.items() if k not in ("model", "prompt_versions")}:
        return None
    if prepared.scoped:
        projection = external_projection.build(conn, row, prepared.as_of)
        if projection.text != prepared.text:
            return None
        return external_projection.attest(conn, row, projection, now)
    proof = _legacy_evidence(conn, prepared, now=now)
    if not proof:
        return None
    if prepared.operation == "conversation":
        refs = (
            ("dialogue_personal", actor),
            ("dialogue_project", project),
            ("message_source", proof.message_id),
        )
    else:
        refs = (("personal", actor), ("project", project), ("case_source", proof.case_version_id))
        proof = replace(proof, audience_digest=_case_audience(conn, project))
    return replace(
        proof,
        consent_refs=tuple((*ref, v) for ref, v in zip(refs, proof.consent_versions, strict=True)),
        policy_digest=_digest(encode([versions, _authority(conn, project, now)])),
    )


def evidence(conn, prepared, *, now=None) -> TransferEvidence | None:
    """Only for this live attempt. The caller still consumes a one-use reservation."""
    previous = conn.row_factory
    try:
        conn.row_factory = Row
        if not prepared.job_id or not prepared.token:
            return None
        if not conn.execute(
            "SELECT 1 FROM external_processing_consents WHERE project_id=? AND allowed=1 LIMIT 1",
            (prepared.project_id,),
        ).fetchone():
            return None
        return _for_job(conn, prepared, int(time()) if now is None else now)
    except (DomainError, KeyError, TypeError, ValueError, IndexError, AttributeError):
        return None
    finally:
        conn.row_factory = previous


def invalidate(conn, project, scope, subject, now):
    """Keep immutable receipts as denial markers, also after a later opt-in."""
    conn.execute(
        """UPDATE external_processing_receipts SET invalidated_at=?
           WHERE project_id=? AND invalidated_at IS NULL AND EXISTS (
             SELECT 1 FROM json_each(consent_refs) r WHERE json_extract(r.value,'$[0]')=?
             AND json_extract(r.value,'$[1]')=?)""",
        (now, project, scope, subject),
    )
    conn.execute(
        """UPDATE ai_jobs SET state='stale',error_code='context_changed',
                  finished_at=coalesce(finished_at,?)
           WHERE project_id=? AND state IN ('queued','succeeded')
           AND id IN (SELECT job_id FROM external_processing_receipts
                       WHERE project_id=? AND invalidated_at IS NOT NULL)""",
        (now, project, project),
    )


def binding(conn, job):
    if conn.execute("PRAGMA user_version").fetchone()[0] < 42:
        return None
    return conn.execute(
        """SELECT r.evidence_hash,r.invalidated_at,r.valid_until,r.policy_version,
                  r.consent_refs,r.audience_hash,j.external_seal,j.project_id,j.input,j.actor_id
           FROM ai_jobs j LEFT JOIN external_processing_receipts r
             ON r.job_id=j.id AND r.project_id=j.project_id
           WHERE j.id=? AND (j.external_seal IS NOT NULL OR r.job_id IS NOT NULL)""",
        (job,),
    ).fetchone()


def matches(conn, prepared, grant, *, save=False):
    proof = binding(conn, prepared.job_id)
    if not grant:
        return False
    digest = seal(grant)
    if prepared.pinned_grant and digest != prepared.pinned_grant:
        return False
    if proof:
        return (
            proof[0] == digest
            and proof[1] is None
            and (proof[2] is None or proof[2] > int(time()))
            and proof[3] == CURRENT_POLICY
            and current_receipt(conn, prepared.job_id, proof)
        )
    if not save:
        return False
    conn.execute(
        """INSERT INTO external_processing_receipts
           (job_id,project_id,policy_version,evidence_hash,consent_refs,audience_hash,valid_until)
           VALUES (?,?,?,?,?,?,?)""",
        (
            prepared.job_id,
            grant.project_id,
            CURRENT_POLICY,
            digest,
            encode(grant.consent_refs),
            grant.audience_digest or _digest(encode([grant.actor_id])),
            grant.valid_until,
        ),
    )
    receipt = binding(conn, prepared.job_id)
    conn.execute(
        "UPDATE ai_jobs SET external_seal=? WHERE id=?",
        (_receipt_seal(conn, prepared.job_id, receipt), prepared.job_id),
    )
    return True


def _receipt_seal(conn, job, proof):
    from backend.services.external_projection import roster

    project, data, actor = proof[7:10]
    versions = json.loads(data)
    people = roster(conn, project)
    if group := versions.get("group_basis"):
        members = {
            r[0]
            for r in conn.execute(
                """SELECT member_id FROM discussion_periods WHERE project_id=? AND discussion_id=?
               AND id IN (SELECT value FROM json_each(?)) AND ended_reason IS NULL""",
                (project, versions["thread_id"], encode(group["period_ids"])),
            )
        }
        people = {k: v for k, v in people.items() if k in members}
    elif versions.get("team_basis"):
        people = {k: v for k, v in people.items() if v[1] in ("member", "teamlead")}
    elif versions.get("thread_id"):
        people = {k: v for k, v in people.items() if v[0] == actor}
    return _digest(
        encode(
            [
                job,
                project,
                actor,
                data,
                list(proof[:6]),
                people,
                audience_revision(conn, project, versions),
                _authority(conn, project, int(time())),
            ]
        )
    )


def _retained_proof(conn: Connection, job: str):
    if conn.execute("PRAGMA user_version").fetchone()[0] < 43:
        return None
    row = conn.execute(
        """SELECT p.origin_hash,p.receipt_hash,j.input,j.fingerprint,j.external_seal
           FROM retained_history_proofs p JOIN ai_jobs j ON j.id=p.job_id
           WHERE j.id=? AND j.operation='conversation' AND j.state='succeeded'""",
        (job,),
    ).fetchone()
    if row and row[0] == _digest(encode([job, *row[2:]])):
        return row[:2]
    return None


def verified_history_origin(conn: Connection, job: str, raw: str, fingerprint: str) -> bool:
    """A missing projection digest is never evidence by itself, even in old databases."""
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        return False
    if not payload.get("projection_digest"):
        return _retained_proof(conn, job) is not None
    if _digest(raw) == fingerprint:
        return True
    # Prompt changes do not withdraw existing answers. All source links must
    # still match the original fingerprint, including transitive dependencies.
    from backend.ai.hako_core import prompt_versions

    basis = payload | {"prompt_versions": asdict(prompt_versions("conversation"))}
    return _digest(encode(basis)) == fingerprint


def compact_dialogue_context(conn: Connection, cutoff: int) -> int:
    """Remove transient fields without granting any new authorization to read a reply."""
    rows = conn.execute(
        """SELECT id,input,fingerprint,state FROM ai_jobs
           WHERE operation='conversation' AND state NOT IN ('queued','running')
             AND coalesce(finished_at,started_at,created_at)<=? AND
             (json_type(input,'$.help_request') IS NOT NULL
              OR json_type(input,'$.projection_digest') IS NOT NULL
              OR json_type(input,'$.source_time') IS NOT NULL)""",
        (cutoff,),
    ).fetchall()
    for job, raw, fingerprint, state in rows:
        data = json.loads(raw)
        digest = data.pop("projection_digest", None)
        data.pop("help_request", None)
        data.pop("source_time", None)
        compact = encode(data)
        receipt = binding(conn, job)
        retain = (
            state == "succeeded"
            and bool(digest)
            and verified_history_origin(conn, job, raw, fingerprint)
            and current_receipt(conn, job, receipt)
        )
        conn.execute("UPDATE ai_jobs SET input=? WHERE id=?", (compact, job))
        if retain:
            # Descendant jobs pin the original seal. Never rewrite it. The
            # second hash still includes the live audience, authority and ACL.
            seal = receipt[6] if receipt else None
            expected = _receipt_seal(conn, job, binding(conn, job)) if receipt else None
            conn.execute(
                """INSERT INTO retained_history_proofs(job_id,origin_hash,receipt_hash)
                   VALUES (?,?,?) ON CONFLICT(job_id) DO NOTHING""",
                (job, _digest(encode([job, compact, fingerprint, seal])), expected),
            )
    return len(rows)


def current_receipt(conn, job, proof=None):
    if proof is None:
        proof = binding(conn, job)
    if proof is None:
        return True
    if not proof[0] or proof[1] is not None or not proof[6] or proof[3] != CURRENT_POLICY:
        return False
    if proof[2] is not None and proof[2] <= int(time()):
        return False
    try:
        actual = _receipt_seal(conn, job, proof)
        if actual != proof[6]:
            retained = _retained_proof(conn, job)
            if not retained or actual != retained[1]:
                return False
        refs = json.loads(proof[4])
        for scope, subject, version in refs:
            consent = _consent(conn, proof[7], scope, subject)
            if not _live(consent) or not consent[5] or consent[4] != version:
                return False
        return bool(refs)
    except (ValueError, KeyError, TypeError, IndexError, DomainError):
        return False


def dependencies(conn, job, versions):
    """Return external roots without any excerpts, or None if lineage has gone stale."""
    roots = versions.get("external_dependencies", [])
    if not isinstance(roots, list):
        return None
    checked = {}
    for entry in roots:
        if not (
            isinstance(entry, list) and len(entry) == 2 and all(isinstance(s, str) for s in entry)
        ):
            return None
        ref, expected = entry
        record = binding(conn, ref)
        if not record or record[6] != expected or not current_receipt(conn, ref, record):
            return None
        checked[ref] = expected
    receipt = binding(conn, job)
    if receipt is not None:
        if not current_receipt(conn, job, receipt):
            return None
        checked[job] = receipt[6]
    return checked
