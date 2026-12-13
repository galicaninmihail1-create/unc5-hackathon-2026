"""Export and selectively move only the authenticated participant's own declarations."""

import hashlib
import json
from time import time
from uuid import uuid4

from backend.ai.hako_context import check_material, select_fields
from backend.api.lobby_models import SkillProfile, SkillWrite
from backend.database.store import encode
from backend.services import (
    conversations,
    governance_policy,
    hako_adaptation,
    hako_memory,
    hako_tool_profile,
)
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
            "tools": hako_tool_profile.declarations(conn, member, epoch, include_custom=True),
        },
    )


def _receipt(row, now):
    return {
        "export_id": row[0],
        "format": row[1],
        "expires_at": row[3],
        "status": "revoked" if row[4] else "expired" if row[3] <= now else "ready",
    }


def _work_context(conn, project, actor):
    from backend.services import defense
    from backend.services.launch import event_data
    from backend.services.technical_state import current_resources, version_links_current
    from backend.services.verification import verification_context

    _, role, _ = governance_policy.identity(conn, project, actor)
    if role not in {"member", "teamlead"}:
        raise not_found("Рабочий контекст")
    work = verification_context(conn, project)
    readiness = defense._projection(conn, project, work)
    resources = {row["id"]: row for row in current_resources(conn, project)}
    exposed_fields = {
        "workspace": (
            "name",
            "stack",
            "product_structure",
            "setup",
            "build",
            "migrations",
            "dependencies",
            "resources",
            "limitations",
            "decisions",
            "demonstration",
        ),
        "component": ("name", "technologies", "responsibilities", "dependencies", "task_ids"),
        "contract": (
            "name",
            "interface_type",
            "providers",
            "consumers",
            "http",
            "inline_spec",
            "reference",
            "inputs",
            "outputs",
            "validation_rules",
            "error_handling",
            "dependency_revisions",
        ),
        "artifact": (
            "name",
            "resource_type",
            "component_id",
            "version_label",
            "reference",
            "commit_hash",
            "setup",
            "migrations",
            "limitations",
            "demonstration",
            "fallback_demo",
        ),
    }
    projected = {
        "plan_id": readiness["plan_id"],
        "requirements_revision_id": readiness["requirements_revision_id"],
        "schedule": select_fields(event_data(conn, project), ("submission_deadline", "defense_at")),
        "requirements": readiness["requirements"],
        "results": readiness["results"],
        "tasks": [
            select_fields(
                item,
                (
                    "id",
                    "version",
                    "title",
                    "goal",
                    "status",
                    "deadline",
                    "planned_start",
                    "planned_end",
                    "depends_on",
                    "criteria",
                    "verification_method",
                ),
            )
            for item in work[2].values()
        ],
        "technical": [
            select_fields(item, ("id", "kind", "version"))
            | {"material": select_fields(item["data"], exposed_fields[item["kind"]])}
            for item in resources.values()
            if item["kind"] in exposed_fields and version_links_current(item["data"], resources)
        ],
        "decisions": [
            dict(zip(("id", "kind", "version", "result_ref"), row, strict=True))
            for row in conn.execute(
                """SELECT id,kind,version,result_ref FROM governance_proposals
                   WHERE project_id=? AND status='accepted' AND kind IN
                     ('requirements','concept','roles','roles_reconfirm','passport',
                      'architecture','plan','replan','responsibility','submit_project',
                      'finalize_project')
                   ORDER BY rowid""",
                (project,),
            )
        ],
    }
    check_material(projected)
    return projected


def _projection(conn, project, actor, sections):
    if sections == ["profile"]:
        return _data(conn, project, actor)[2]
    result = {"scope": "personal_project_data"}
    if "profile" in sections:
        result.update(_data(conn, project, actor)[2])
        result["scope"] = "personal_project_data"
    if "direction_preferences" in sections:
        member, epoch, _ = _data(conn, project, actor)
        result["direction_preferences"] = hako_adaptation.direction_records(conn, member, epoch)
    if "work_context" in sections:
        result["work_context"] = _work_context(conn, project, actor)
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


def _copy_directions(conn, selection, origin, destination):
    def records(scope):
        return {r["direction"]: r for r in hako_adaptation.direction_records(conn, *scope)}

    before, after = records(origin), records(destination)
    for option in selection:
        value = before.get(option.direction)
        current = after.get(option.direction, {})
        if (
            value is None
            or value["version"] != option.source_version
            or current.get("version", 0) != option.expected_version
        ):
            raise DomainError("version_conflict", "Уточните версии настроек направления.")
        check_material(option.direction)
        merged = current | {field: value[field] for field in option.fields}
        hako_adaptation.record_preference(
            conn,
            *destination,
            option.direction,
            option.expected_version,
            merged.get("familiarity", "unknown"),
            merged.get("depth"),
        )


def transfer(repo, lobby, project, actor, key, body):
    conn = repo.connection
    member, epoch, target = _data(conn, project, actor)
    source_project = str(body.source_project_id)
    if project == source_project:
        raise DomainError("invalid_transfer_project", "Выберите другой проект.", 422)
    origin, source_epoch, source = _data(conn, source_project, actor)
    body_data = body.model_dump(mode="json")
    body_data["fields"] = sorted(body.fields)
    if not body.source_tools:
        body_data.pop("source_tools")
        body_data.pop("target_tools")
    result = {"fields": sorted(body.fields), "tools": sorted(body.source_tools)}
    if body.directions:
        body_data["directions"] = [
            item.model_dump(mode="json") | {"fields": sorted(item.fields)}
            for item in sorted(body.directions, key=lambda option: option.direction)
        ]
        result["directions"] = {
            item.direction: item.expected_version + 1 for item in body.directions
        }
    else:
        body_data.pop("directions")
    tools = result["tools"]
    digest = _digest(body_data)
    previous = conn.execute(
        """SELECT digest,resulting_version FROM personal_data_transfers
           WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
        (project, member, epoch, key),
    ).fetchone()
    if previous:
        if previous[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим переносом.")
        return result | {"version": previous[1]}
    if (source["profile_version"], target["profile_version"]) != (
        body.source_version,
        body.expected_version,
    ):
        raise DomainError("version_conflict", "Версия анкеты изменилась.")
    if body.directions:
        _copy_directions(conn, body.directions, (origin, source_epoch), (member, epoch))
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
        selected = {field: source["profile"][field] for field in body.fields}
        check_material(selected)
        document = target["profile"] | selected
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
    return result | {"version": version}


def _history_revision(conn, access):
    from backend.services import sync_feed

    thread = access.thread_id
    counter = conn.execute(
        "SELECT last_sequence FROM chat_threads WHERE id=? AND kind='private'", (thread,)
    ).fetchone()
    last = counter[0] if counter else 0
    # Another session may have just approved a memory or shared an excerpt.
    # Require a fresh confirmation for that changed scope too.
    revisions = [
        list(row)
        for row in conn.execute(
            """SELECT id,version,state_version FROM hako_memory_revisions WHERE thread_id=?
           UNION ALL SELECT id,version,0 FROM discussion_excerpt_grants
           WHERE source_thread_id=? ORDER BY 1,2""",
            (thread, thread),
        )
    ]
    signed = sync_feed.encode_cursor(
        conn,
        "personal-history-deletion",
        [
            conversations._scope_tag(conn, access, None),
            last,
            revisions,
        ],
    )
    return last, _digest(signed)


def history_basis(conn, project: str, actor: str) -> dict:
    _, access = conversations._spaces(conn, project, actor)
    return {
        "scope": "personal_history",
        "object_id": access.thread_id,
        "version": _history_revision(conn, access)[1],
    }


def delete_history(conn, project: str, actor: str, key: str, body, now: int) -> dict:
    from uuid import uuid5

    from backend.services import account_lifecycle, sync_publish

    _, access = conversations._spaces(conn, project, actor)
    thread = access.thread_id
    if str(body.object_id) != thread:
        raise not_found("Личная история")
    action = _digest([thread, access.epoch, key])
    request = action + ":" + body.expected_version
    result = {"status": "deleted", "receipt_id": str(uuid5(body.object_id, request))}
    prior = conn.execute(
        """SELECT request_digest FROM privacy_revocations WHERE kind='history'
           AND target=? AND substr(request_digest,1,64)=?""",
        (thread, action),
    ).fetchone()
    if prior:
        if prior[0] != request:
            raise DomainError("idempotency_conflict", "Ключ связан с другим удалением.")
        return result
    cutoff, expected = _history_revision(conn, access)
    if (
        expected != body.expected_version
        or not conn.execute(
            "SELECT 1 FROM chat_messages WHERE thread_id=? LIMIT 1", (thread,)
        ).fetchone()
    ):
        raise DomainError("version_conflict", "Обновите личную историю перед удалением.")
    conn.execute(
        """INSERT INTO privacy_revocations(kind,target,version,withdrawn_at,request_digest)
           VALUES ('history',?,?,?,?)""",
        (thread, cutoff, now, request),
    )
    account_lifecycle.clear_history(conn, thread, cutoff, now)
    for event in ("chat_changed", "memory_changed"):
        sync_publish.publish(
            conn,
            project,
            sync_publish.personal(str(access.member.membership_id)),
            event,
            None,
            None,
            None,
            str(uuid4()),
            sync_publish.stamp(),
        )
    return result
