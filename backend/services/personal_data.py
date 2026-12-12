"""Export and selectively move only the authenticated participant's own declarations."""

import hashlib
import json
from time import time
from uuid import uuid4

from backend.api.lobby_models import SkillProfile, SkillWrite
from backend.database.store import encode
from backend.services import conversations, governance_policy, hako_memory, hako_tool_profile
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


def _projection(conn, project, actor, sections):
    if sections == ["profile"]:
        return _data(conn, project, actor)[2]
    result = {"scope": "personal_project_data"}
    if "profile" in sections:
        result.update(_data(conn, project, actor)[2])
        result["scope"] = "personal_project_data"
    if "personal_history" in sections or "personal_memory" in sections:
        _, private = conversations._spaces(conn, project, actor)
        if "personal_history" in sections:
            result["personal_history"] = conversations.export_private_history(conn, private)
        if "personal_memory" in sections:
            result["personal_memory"] = [
                item
                for item in hako_memory.listing(conn, private.member, -1, 0)
                if item["state"] == "consented"
            ]
    return result


def issue(conn, project, actor, key, format_, now, selection):
    member, _, epoch = governance_policy.identity(conn, project, actor)
    sections = sorted(selection)
    prior = conn.execute(
        """SELECT id,format,data_digest,expires_at,revoked_at,sections
           FROM personal_data_exports
           WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if prior:
        if prior[1] != format_ or json.loads(prior[5]) != sections:
            raise DomainError("idempotency_conflict", "Ключ связан с другим экспортом.")
        return _receipt(prior, now)
    data = _projection(conn, project, actor, sections)
    identifier, expires = str(uuid4()), now + 24 * 60 * 60
    stamp = _digest(data)
    conn.execute(
        """INSERT INTO personal_data_exports
           (id,project_id,member_id,epoch,request_key,format,data_digest,expires_at,sections)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (identifier, project, member, epoch, key, format_, stamp, expires, encode(sections)),
    )
    return _receipt((identifier, format_, stamp, expires, None), now)


def _own_export(conn, project, actor, identifier):
    member, _, epoch = governance_policy.identity(conn, project, actor)
    row = conn.execute(
        """SELECT id,format,data_digest,expires_at,revoked_at,sections
           FROM personal_data_exports WHERE project_id=? AND member_id=? AND epoch=? AND id=?""",
        (project, member, epoch, identifier),
    ).fetchone()
    if row is None:
        raise not_found("Экспорт")
    return row


def download(conn, project, actor, identifier, now):
    row = _own_export(conn, project, actor, identifier)
    if row[4] is not None:
        raise not_found("Экспорт")
    if row[3] <= now:
        raise DomainError("export_expired", "Срок ссылки истёк.")
    sections = json.loads(row[5])
    data = _projection(conn, project, actor, sections)
    if row[2] != _digest(data):
        raise DomainError("export_source_changed", "Основания экспорта изменились.")
    if row[1] == "json":
        return json.dumps(data, ensure_ascii=False, indent=2), "application/json", "json"
    lines = json.dumps(data, ensure_ascii=False, indent=2).splitlines()
    title = "# Мой профиль в HAKAI" if sections == ["profile"] else "# Мои данные в HAKAI"
    return title + "\n\n" + "\n".join(f"    {line}" for line in lines) + "\n", "text/markdown", "md"


def revoke(conn, project, actor, identifier, now):
    row = _own_export(conn, project, actor, identifier)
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
    if not body.source_tools:
        body_data.pop("source_tools")
        body_data.pop("target_tools")
    tools = sorted(body.source_tools)
    digest = _digest(body_data)
    previous = conn.execute(
        """SELECT digest,resulting_version FROM personal_data_transfers
           WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if previous:
        if previous[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим переносом.")
        return {"version": previous[1], "fields": sorted(body.fields), "tools": tools}
    if (source["profile_version"], target["profile_version"]) != (
        body.source_version,
        body.expected_version,
    ):
        raise DomainError("version_conflict", "Версия анкеты изменилась.")
    if tools:
        from backend.api.hako_skills import ToolChange

        sources = {item["id"]: item["version"] for item in source["tools"]}
        destinations = {item["id"]: item["version"] for item in target["tools"]}
        if any(
            sources.get(tool) != body.source_tools[tool]
            or destinations.get(tool, 0) != body.target_tools[tool]
            for tool in tools
        ):
            raise DomainError("version_conflict", "Обновите сведения об инструментах.")
        for tool in tools:
            if tool not in destinations:
                hako_tool_profile.change(
                    conn,
                    member,
                    epoch,
                    tool,
                    ToolChange(expected_version=0, availability="unknown", access="unknown"),
                    int(time()),
                )
    version = target["profile_version"]
    if body.fields:
        document = target["profile"] | {field: source["profile"][field] for field in body.fields}
        updated = lobby.save_skills(
            project,
            actor,
            SkillWrite(
                expected_version=body.expected_version, data=SkillProfile.model_validate(document)
            ),
            repository=repo,
        )
        version = updated["version"]
    conn.execute(
        "INSERT INTO personal_data_transfers VALUES (?,?,?,?,?,?)",
        (project, member, epoch, key, digest, version),
    )
    return {"version": version, "fields": sorted(body.fields), "tools": tools}
