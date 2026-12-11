"""Export and selectively move only the authenticated participant's own declarations."""

import hashlib
import json
from uuid import uuid4

from backend.api.lobby_models import SkillProfile, SkillWrite
from backend.database.store import encode
from backend.services import governance_policy, hako_tool_profile
from backend.services.errors import DomainError, not_found
from backend.services.lobby import _own_skill


def _digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


def _data(conn, project, actor):
    member, _, epoch = governance_policy.identity(conn, project, actor)
    _, raw, version = _own_skill(conn, project, actor)
    skills = SkillProfile.model_validate_json(raw) if raw else SkillProfile()
    return (
        member,
        epoch,
        {
            "scope": "personal_profile",
            "profile_version": version or 0,
            "profile": skills.model_dump(mode="json"),
            "tools": hako_tool_profile.declarations(conn, member, epoch),
        },
    )


def _receipt(row, now):
    return {
        "export_id": row[0],
        "format": row[1],
        "expires_at": row[3],
        "status": "revoked" if row[4] else "expired" if row[3] <= now else "ready",
    }


def issue(conn, project, actor, key, format_, now):
    member, epoch, profile = _data(conn, project, actor)
    prior = conn.execute(
        """SELECT id,format,data_digest,expires_at,revoked_at FROM personal_data_exports
           WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if prior:
        if prior[1] != format_:
            raise DomainError("idempotency_conflict", "Ключ связан с другим экспортом.")
        return _receipt(prior, now)
    identifier, expires = str(uuid4()), now + 24 * 60 * 60
    stamp = _digest(profile)
    conn.execute(
        "INSERT INTO personal_data_exports VALUES (?,?,?,?,?,?,?,?,NULL)",
        (identifier, project, member, epoch, key, format_, stamp, expires),
    )
    return _receipt((identifier, format_, stamp, expires, None), now)


def _own_export(conn, project, actor, identifier):
    member, epoch, profile = _data(conn, project, actor)
    row = conn.execute(
        """SELECT id,format,data_digest,expires_at,revoked_at FROM personal_data_exports
           WHERE project_id=? AND member_id=? AND epoch=? AND id=?""",
        (project, member, epoch, identifier),
    ).fetchone()
    if row is None:
        raise not_found("Экспорт")
    return row, profile


def download(conn, project, actor, identifier, now):
    row, profile = _own_export(conn, project, actor, identifier)
    if row[4] is not None:
        raise not_found("Экспорт")
    if row[3] <= now:
        raise DomainError("export_expired", "Срок ссылки истёк.")
    if row[2] != _digest(profile):
        raise DomainError("export_source_changed", "Данные профиля изменились.")
    if row[1] == "json":
        return json.dumps(profile, ensure_ascii=False, indent=2), "application/json", "json"
    # Indentation keeps profile text inside a code block even if it contains Markdown.
    lines = json.dumps(profile, ensure_ascii=False, indent=2).splitlines()
    data = "# Мой профиль в HAKAI\n\n" + "\n".join(f"    {line}" for line in lines) + "\n"
    return data, "text/markdown", "md"


def revoke(conn, project, actor, identifier, now):
    row, _ = _own_export(conn, project, actor, identifier)
    conn.execute(
        "UPDATE personal_data_exports SET revoked_at=coalesce(revoked_at,?) WHERE id=?",
        (now, row[0]),
    )


def transfer(repo, lobby, project, actor, key, body):
    conn = repo.connection
    member, epoch, target = _data(conn, project, actor)
    source_project = str(body.source_project_id)
    if project == source_project:
        raise DomainError("invalid_transfer_project", "Выберите другой проект.", 422)
    _, _, source = _data(conn, source_project, actor)
    body_data = body.model_dump(mode="json")
    body_data["fields"] = sorted(body.fields)
    digest = _digest(body_data)
    previous = conn.execute(
        """SELECT digest,resulting_version FROM personal_data_transfers
           WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if previous:
        if previous[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим переносом.")
        return {"version": previous[1], "fields": sorted(body.fields)}
    if (source["profile_version"], target["profile_version"]) != (
        body.source_version,
        body.expected_version,
    ):
        raise DomainError("version_conflict", "Версия анкеты изменилась.")
    document = target["profile"] | {field: source["profile"][field] for field in body.fields}
    updated = lobby.save_skills(
        project,
        actor,
        SkillWrite(
            expected_version=body.expected_version, data=SkillProfile.model_validate(document)
        ),
        repository=repo,
    )
    conn.execute(
        "INSERT INTO personal_data_transfers VALUES (?,?,?,?,?,?)",
        (project, member, epoch, key, digest, updated["version"]),
    )
    return {"version": updated["version"], "fields": sorted(body.fields)}
