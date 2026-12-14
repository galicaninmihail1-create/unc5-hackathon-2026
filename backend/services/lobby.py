"""Project settings, personal profiles and a consistent lobby snapshot."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime
from sqlite3 import Connection

from backend.api.lobby_models import (
    AvatarProfile,
    AvatarWrite,
    ConfirmTeam,
    EventDetails,
    EventWrite,
    SkillProfile,
    SkillWrite,
)
from backend.config import Settings
from backend.database.lobby import bump_lobby, lobby_revision
from backend.database.membership import active_role, record_event
from backend.database.store import Database, Repository, encode
from backend.services import governance_policy
from backend.services.auth import forbidden
from backend.services.cases import case_lobby_state
from backend.services.errors import DomainError, not_found
from backend.services.hako_jobs import launch_ai_state, lobby_analysis
from backend.services.launch import launch_status
from backend.services.projects import now, require


def _check_version(expected: int, current: int) -> None:
    if expected != current:
        raise DomainError("version_conflict", "Данные изменились. Загрузите текущую версию.")


def _event(project: dict) -> EventDetails:
    return EventDetails.model_validate(project.get("event", {}))


def _skill(raw: str | None, version: int | None, event: EventDetails) -> dict:
    data = SkillProfile.model_validate_json(raw) if raw else SkillProfile()
    return {
        "data": data,
        "version": version or 0,
        "complete": data.complete(event),
        "incompatible_availability_indices": data.incompatible_availability(event),
    }


def _avatar(raw: str | None) -> AvatarProfile:
    return AvatarProfile.model_validate_json(raw) if raw else AvatarProfile()


def _role(conn: Connection, project: str, user: str, *, lead: bool = False) -> str:
    role = active_role(conn, project, user)
    if role is None:
        raise not_found("Проект")
    if lead and role != "teamlead":
        raise forbidden()
    return role


def _own_skill(conn: Connection, project: str, user: str) -> tuple:
    if _role(conn, project, user) == "mentor":
        raise forbidden()
    return conn.execute(
        """SELECT m.id, s.data, s.version FROM project_memberships m
           LEFT JOIN skill_profiles s ON s.membership_id = m.id
           WHERE m.project_id = ? AND m.user_id = ?""",
        (project, user),
    ).fetchone()


def _roster(conn: Connection, project: str) -> list[tuple]:
    return conn.execute(
        """SELECT m.id, m.user_id, u.display_name, m.role, s.data, s.version, a.data
           FROM project_memberships m JOIN users u ON u.id = m.user_id
           LEFT JOIN skill_profiles s ON s.membership_id = m.id
           LEFT JOIN avatar_profiles a ON a.user_id = u.id
           WHERE m.project_id = ? AND m.state = 'active' ORDER BY u.display_name, m.id""",
        (project,),
    ).fetchall()


def _confirmation(conn: Connection, project: str) -> dict | None:
    row = conn.execute(
        """SELECT id, actor_id, occurred_at, details FROM membership_events
           WHERE project_id = ? AND kind = 'team_confirmed' ORDER BY rowid DESC LIMIT 1""",
        (project,),
    ).fetchone()
    if row is None:
        return None
    return json.loads(row[3]) | {
        "id": row[0],
        "author_id": row[1],
        "confirmed_at": datetime.fromtimestamp(row[2], tz=UTC),
    }


def _composition_conditions(event: EventDetails, roster: list[dict]) -> list[str]:
    conditions = []
    count = sum(m["role"] != "mentor" for m in roster)
    if event.expected_participants is None:
        conditions.append("expected_participants_missing")
    elif count < event.expected_participants:
        conditions.append("participants_missing")
    if any(m["skills_complete"] is False for m in roster):
        conditions.append("skills_incomplete")
    return conditions


def _snapshot(
    conn: Connection,
    project: dict,
    role: str,
    settings: Settings,
    *,
    include_launch_ai: bool = True,
) -> dict:
    project_id = project["id"]
    event = _event(project)
    roster = [
        {
            "id": member,
            "user_id": user,
            "display_name": label,
            "role": system_role,
            "avatar": _avatar(avatar),
            "skills_complete": (
                None
                if "mentor" in (role, system_role)
                else _skill(skill, version, event)["complete"]
            ),
        }
        for member, user, label, system_role, skill, version, avatar in _roster(conn, project_id)
    ]
    total = sum(m["role"] != "mentor" for m in roster)
    pending = None
    confirmation = _confirmation(conn, project_id)
    revision = lobby_revision(conn, project_id)
    status = "unconfirmed"
    if confirmation:
        status = "confirmed" if confirmation["lobby_version"] == revision else "needs_review"
        if role != "teamlead":
            confirmation.pop("reason")
    if role == "teamlead":
        pending = conn.execute(
            """SELECT COUNT(*) FROM project_memberships
               WHERE project_id = ? AND state = 'pending'""",
            (project_id,),
        ).fetchone()[0]
    personal = project.get("project_kind") == "own"
    missing = [] if personal else event.missing_fields()
    composition = _composition_conditions(event, roster)
    if personal:
        composition = [item for item in composition if item != "expected_participants_missing"]
    conditions = [*(f"event.{field}" for field in missing)]
    if status != "confirmed":
        conditions.extend(composition)
        conditions.append("team_confirmation_required")
    case_state = case_lobby_state(conn, project_id)
    if case_state["case_status"] == "missing":
        conditions.append("case_missing")
    elif case_state["case_status"] == "failed":
        conditions.append("case_extraction_failed")
    if case_state["requirements_needs_review"]:
        conditions.append("requirements_need_review")
    elif not case_state["has_approved_requirements"]:
        conditions.append("requirements_approval_required")
    ready_for_roles = status == "confirmed" and case_state["has_approved_requirements"]
    launch = launch_status(conn, project_id)
    if include_launch_ai and role != "mentor":
        launch["ai_operations"] = launch_ai_state(conn, project_id, settings)
    conditions.extend(launch["missing_conditions"])
    return {
        "project": project,
        "lobby_version": revision,
        "expected_participants": event.expected_participants,
        "active_participants": total,
        "pending_count": pending,
        "members": roster,
        "mentor_connected": any(m["role"] == "mentor" for m in roster),
        "confirmation_status": status,
        "confirmation": confirmation,
        "missing_event_fields": missing,
        "composition_conditions": composition,
        "missing_conditions": conditions,
        **case_state,
        **lobby_analysis(conn, project_id, case_state["case_version_id"], settings),
        "ready_for_roles": ready_for_roles,
        "launch": launch,
        "ready_for_planning": launch["ready_for_planning"] and not missing,
    }


class LobbyService:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database, self.settings = database, settings

    def snapshot(self, project: str, user: str) -> dict:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project, user)
            role = _role(repo.connection, project, user)
            result = _snapshot(
                repo.connection, require(repo, "projects", project), role, self.settings
            )
            if role == "mentor":
                result["case_analysis_job_id"] = None
                result["has_case_proposals"] = False
            return result

    def update_event(self, project: str, user: str, body: EventWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            governance_policy.require_input_admin(conn, project, user)
            data = require(repo, "projects", project)
            version = data.get("event_version", 0)
            _check_version(body.expected_version, version)
            previous = _event(data)
            if previous == body.event:
                return data
            before = previous.model_dump(
                mode="json", include={"starts_at", "submission_deadline", "defense_at"}
            )
            after = body.event.model_dump(mode="json", include=before.keys())
            if before != after:
                availability = [
                    {
                        "membership_id": member_id,
                        "profile_version": version,
                        "windows": json.loads(raw),
                    }
                    for member_id, version, raw in conn.execute(
                        """SELECT m.id,s.version,json_extract(s.data,'$.availability')
                           FROM project_memberships m JOIN skill_profiles s ON s.membership_id=m.id
                           WHERE m.project_id=? AND m.state='active'
                             AND json_type(s.data,'$.availability')='array'
                           ORDER BY m.id""",
                        (project,),
                    )
                ]
                record_event(
                    conn,
                    project,
                    user,
                    "event_window_changed",
                    previous=before,
                    current=after,
                    submitted_availability=availability,
                    previous_event_version=version,
                    event_version=version + 1,
                )
            data.update(
                event=body.event.model_dump(mode="json"),
                event_version=version + 1,
                updated_at=now(),
            )
            bump_lobby(conn, project)
            changed = repo.save("projects", data)
            if conn.execute("PRAGMA user_version").fetchone()[0] >= 37:
                from backend.services import defense_format, sync_publish
                from backend.services.addressed import Addressed

                people = sync_publish.roster(conn, project)
                when = int(datetime.now(UTC).timestamp())
                Addressed(conn, project, "defense", when, people).finish()
                defense_format.retire(conn, project, people, when, ended=True)
            return changed

    def confirm(
        self,
        project: str,
        user: str,
        body: ConfirmTeam,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None:
                _role(conn, project, user, lead=True)
                governance_policy.require_direct(conn, project, user)
            data = require(repo, "projects", project)
            snapshot = _snapshot(conn, data, "teamlead", self.settings)
            _check_version(body.expected_version, snapshot["lobby_version"])
            if snapshot["confirmation_status"] == "confirmed":
                if snapshot["confirmation"]["reason"] == body.reason:
                    return snapshot
                raise DomainError("team_already_confirmed", "Эта версия состава уже подтверждена.")
            if snapshot["composition_conditions"] and not body.reason:
                raise DomainError(
                    "confirmation_reason_required", "Укажите причину исключения.", 422
                )
            record_event(
                conn,
                project,
                user,
                "team_confirmed",
                lobby_version=snapshot["lobby_version"],
                member_ids=[m["id"] for m in snapshot["members"]],
                reason=body.reason,
                incomplete=bool(snapshot["composition_conditions"]),
            )
            return _snapshot(conn, data, "teamlead", self.settings)

    def my_membership(self, project: str, user: str) -> dict:
        with self.database.transaction() as repo:
            row = repo.connection.execute(
                """SELECT id, role, state FROM project_memberships
                   WHERE project_id = ? AND user_id = ?""",
                (project, user),
            ).fetchone()
            if row is None:
                raise not_found("Членство")
            return dict(id=row[0], project_id=project, role=row[1], state=row[2])

    def own_skills(self, project: str, user: str) -> dict:
        with self.database.transaction() as repo:
            _, raw, version = _own_skill(repo.connection, project, user)
            return _skill(raw, version, _event(require(repo, "projects", project)))

    def save_skills(
        self,
        project: str,
        user: str,
        body: SkillWrite,
        *,
        repository: Repository | None = None,
    ) -> dict:
        transaction = (
            nullcontext(repository) if repository else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            member, raw, version = _own_skill(conn, project, user)
            event = _event(require(repo, "projects", project))
            version = version or 0
            _check_version(body.expected_version, version)
            if not body.data.within_event(event):
                raise DomainError(
                    "availability_outside_event", "Интервал вне сроков мероприятия.", 422
                )
            previous = _skill(raw, version, event)["data"]
            if previous == body.data:
                return _skill(raw, version, event)
            updated = body.data.model_dump(mode="json")
            conn.execute(
                """INSERT INTO skill_profiles VALUES (?, ?, ?)
                   ON CONFLICT(membership_id) DO UPDATE SET data=excluded.data,
                   version=excluded.version""",
                (member, encode(updated), version + 1),
            )
            if previous.model_dump(exclude={"private_constraints"}) != body.data.model_dump(
                exclude={"private_constraints"}
            ):
                bump_lobby(conn, project)
            return {
                "version": version + 1,
                "data": body.data,
                "complete": body.data.complete(event),
                "incompatible_availability_indices": [],
            }

    def team_skills(self, project: str, user: str) -> list[dict]:
        with self.database.transaction() as repo:
            conn = repo.connection
            _role(conn, project, user, lead=True)
            event = _event(require(repo, "projects", project))
            result = []
            for member, _, _, role, raw, version, _ in _roster(conn, project):
                if role != "mentor":
                    profile = _skill(raw, version, event)
                    profile["data"] = profile["data"].model_dump(exclude={"private_constraints"})
                    result.append(profile | {"membership_id": member})
            return result

    def get_avatar(self, user: str) -> dict:
        with self.database.transaction() as repo:
            row = repo.connection.execute(
                "SELECT data, version FROM avatar_profiles WHERE user_id = ?", (user,)
            ).fetchone()
            return (
                {"version": row[1], "data": _avatar(row[0])}
                if row
                else {"version": 0, "data": AvatarProfile()}
            )

    def save_avatar(self, user: str, body: AvatarWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            row = conn.execute(
                "SELECT data, version FROM avatar_profiles WHERE user_id = ?", (user,)
            ).fetchone()
            version = row[1] if row else 0
            _check_version(body.expected_version, version)
            if _avatar(row[0] if row else None) != body.data:
                version += 1
                conn.execute(
                    """INSERT INTO avatar_profiles VALUES (?, ?, ?)
                       ON CONFLICT(user_id) DO UPDATE SET data=excluded.data,
                       version=excluded.version""",
                    (user, encode(body.data.model_dump(mode="json")), version),
                )
            return {"version": version, "data": body.data}
