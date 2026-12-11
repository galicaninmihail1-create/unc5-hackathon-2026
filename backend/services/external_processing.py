"""Local consent records and a live, positive validation seam for a future transport."""

import hashlib
import json
from dataclasses import dataclass
from time import time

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


@dataclass(frozen=True)
class TransferEvidence:
    project_id: str
    actor_id: str
    case_version_id: str
    provider: str
    category: str
    policy_version: int
    projection_digest: str
    consent_versions: tuple[int, int, int]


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
    check_material(json.loads(text))
    return _digest(text)


def _authority(conn, project, now):
    state = governance_policy.read(conn, project, now)
    return [state.mode, state.version, state.leader, state.coordinator]


def _consent(conn, project, scope, subject):
    return conn.execute(
        """SELECT c.actor_id,c.membership_id,c.epoch,c.policy_version,c.version,c.allowed,
                  c.evidence,c.recorded_at,m.state,m.role,coalesce(e.version,0)
           FROM external_processing_consents c
           JOIN project_memberships m ON m.id=c.membership_id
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
    return body.expected_version + 1


def set_project_permissions(conn, project, actor, body, now):
    identity = governance_policy.identity(conn, project, actor)
    return _store(
        conn,
        project,
        "project",
        project,
        actor,
        identity,
        body,
        _authority(conn, project, now),
        now,
    )


def _own_scope(conn, project, actor, source_id, *, allow):
    if source_id is None:
        return "personal", actor, []
    case = _case(conn, project, source_id)
    if case is None or case[1] != actor:
        raise not_found("Источник")
    if allow:
        evidence = [_projection(project, case)]
    else:
        try:
            evidence = [_projection(project, case)]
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


def revoke_project(conn, project, actor, token, key, body):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    identity = governance_policy.identity(conn, project, actor)
    now = int(time())
    consent = _consent(conn, project, "project", project)
    state = governance_policy.read(conn, project, now)
    if body.allow or (actor != state.owner and (consent is None or consent[0] != actor)):
        raise DomainError("external_consent_forbidden", "Недоступное действие.", 403)
    return _change_scope(
        conn,
        project,
        "project",
        project,
        actor,
        identity,
        key,
        body,
        _authority(conn, project, now),
        None,
    )


def project_view(conn, project, actor, token):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    governance_policy.identity(conn, project, actor)
    now = int(time())
    return _view(
        "project", None, _consent(conn, project, "project", project), _authority(conn, project, now)
    )


def evidence(conn, prepared, *, now=None) -> TransferEvidence | None:
    """Check all independent consents against the exact outbound case projection.

    Use inside the existing queue lease transaction. The штатный worker does not
    install this callback before the separately approved transport handoff.
    """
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
        if json.loads(project_consent[6]) != authority or json.loads(source_consent[6]) != [digest]:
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


def admits(conn, prepared):
    return evidence(conn, prepared) is not None
