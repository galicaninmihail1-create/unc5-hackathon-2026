"""Versioned human decisions for roles, concepts and the project passport."""

import json
from contextlib import nullcontext
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import uuid4

from backend.api.launch_models import (
    Concept,
    ConceptDecision,
    ConceptsWrite,
    Decision,
    Feedback,
    PassportWrite,
    RolesContent,
    RolesWrite,
)
from backend.api.lobby_models import EventDetails
from backend.database.governance import own_project
from backend.database.launch import SKILL_FIELDS, latest, participants, stage_basis, stages
from backend.database.membership import active_role, record_event
from backend.database.store import Database, Repository, encode
from backend.services import governance_policy
from backend.services.auth import forbidden
from backend.services.coverage import accept_gaps, assess_gaps
from backend.services.errors import DomainError, not_found
from backend.services.projects import now, require


def head_version(conn: Connection, project: str, kind: str) -> int:
    head = latest(conn, project, kind)
    return head["version"] if head else 0


def check_version(expected: int, actual: int) -> None:
    if expected != actual:
        raise DomainError(
            "version_conflict", "Данные запуска изменились. Загрузите текущую версию."
        )


def need_basis(conn: Connection, project: str, kind: str, phase: str | None = None) -> dict:
    basis = stage_basis(conn, project, kind, phase)
    if basis is None:
        raise DomainError("launch_prerequisites", "Подтвердите актуальные входные данные этапа.")
    return basis


def requirements(conn: Connection, project: str, basis: dict) -> dict[str, dict]:
    row = conn.execute(
        """SELECT items FROM requirement_revisions
           WHERE project_id=? AND id=? AND kind='approved'""",
        (project, basis["requirements_id"]),
    ).fetchone()
    if row is None:
        raise not_found("Требования")
    return {i["id"]: i for i in json.loads(row[0]) if i["review_status"] == "confirmed"}


def _references(ids: list[str], reqs: dict) -> None:
    if any(id_ not in reqs for id_ in ids):
        raise DomainError(
            "invalid_requirement_reference", "Требование не входит в текущий набор.", 422
        )


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


def _skills(profile: dict) -> set[str]:
    return {_normalized(s) for key in SKILL_FIELDS for s in profile.get(key, [])}


def role_diagnostics(
    content: RolesContent,
    people: dict[str, dict],
    reqs: dict,
    *,
    ai: bool = False,
) -> dict:
    members, covered, signals = set(), set(), []
    for assignment in content.assignments:
        member = str(assignment.membership_id)
        if member not in people or member in members:
            raise DomainError("invalid_role_member", "Назначение требует активного участника.", 422)
        members.add(member)
        directions = [assignment.primary, *assignment.additional]
        if len({_normalized(d) for d in directions}) != len(directions):
            raise DomainError("duplicate_direction", "Направления участника повторяются.", 422)
        ids = [str(id_) for id_ in assignment.requirement_ids]
        _references(ids, reqs)
        covered.update(ids)
        profile = people[member]
        available = {
            k for k, v in profile.items() if v is not None and (v != [] or k == "availability")
        }
        if set(assignment.evidence_fields) - available or (
            ai and not assignment.evidence_fields and (available or not assignment.risks)
        ):
            raise DomainError(
                "invalid_skill_basis", "Обоснование не опирается на данные анкеты.", 422
            )
        wanted = profile.get("preferred_directions", [])
        signals.append(
            {
                "membership_id": member,
                "undeclared_skills": [
                    skill
                    for skill in assignment.required_skills
                    if _normalized(skill) not in _skills(profile)
                ],
                "availability": "unknown"
                if profile.get("availability") is None
                else "none"
                if not profile["availability"]
                else "declared",
                "potential_overload": len(directions) > 1 or len(assignment.responsibilities) > 3,
                "preference_alignment": (
                    None
                    if not wanted
                    else bool(
                        {_normalized(d) for d in directions} & {_normalized(w) for w in wanted}
                    )
                ),
                "profile_missing": not available,
            }
        )
    return {
        "member_signals": signals,
        "unassigned_members": sorted(people.keys() - members),
        "uncovered_mandatory": sorted(
            i for i, req in reqs.items() if req["mandatory"] and i not in covered
        ),
    }


def compare_concept(
    concept: Concept, reqs: dict, people: dict, event: dict, revision: str | None = None
) -> dict:
    ids = [str(c.requirement_id) for c in concept.coverage]
    _references(ids, reqs)
    if len(set(ids)) != len(ids):
        raise DomainError("duplicate_coverage", "Требование указано в концепции дважды.", 422)
    for feature in concept.mvp:
        feature_ids = [str(r) for r in feature.requirement_ids]
        _references(feature_ids, reqs)
        if set(feature_ids) - set(ids):
            raise DomainError(
                "feature_without_coverage", "Укажите способ учёта требования MVP.", 422
            )
    skills = set().union(*(_skills(p) for p in people.values()))
    missing = {i for i, req in reqs.items() if req["mandatory"] and i not in ids}
    gaps, errors = assess_gaps(concept.coverage_gaps, missing, revision)
    if invalid := next((issue for issue in errors if issue["code"] != "mandatory_uncovered"), None):
        raise DomainError(invalid["code"], "Уточните ссылку на пропущенное требование.", 422)
    return {
        "declared_coverage": ids,
        "missing_mandatory": sorted(missing),
        "partial": bool(missing),
        "coverage_gaps": gaps,
        "coverage_errors": errors,
        "undeclared_competencies": [
            s for s in concept.competencies if _normalized(s) not in skills
        ],
        "complexity_estimate": concept.complexity,
        "time_rationale": concept.time_rationale,
        "team_members_with_declared_windows": sum(
            bool(p.get("availability")) for p in people.values()
        ),
        "team_members_without_windows": sum(p.get("availability") == [] for p in people.values()),
        "submission_deadline": event.get("submission_deadline"),
        "unknowns": concept.questions,
        "risks": concept.risks,
        "critique": concept.critique,
    }


def event_data(conn: Connection, project: str) -> dict:
    row = conn.execute(
        "SELECT json_extract(data,'$.event') FROM projects WHERE id=?", (project,)
    ).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _save(
    conn: Connection,
    project: str,
    kind: str,
    actor: str,
    basis: dict,
    data: dict,
    state: str = "draft",
    phase: str | None = None,
    reason: str = "",
) -> dict:
    id_, timestamp = str(uuid4()), now()
    version = head_version(conn, project, kind) + 1
    conn.execute(
        """INSERT INTO launch_versions(id,project_id,kind,version,state,phase,case_version_id,
               requirements_id,author_id,created_at,reason,basis,data)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            id_,
            project,
            kind,
            version,
            state,
            phase,
            basis["case_version_id"],
            basis["requirements_id"],
            actor,
            timestamp,
            reason,
            encode(basis),
            encode(data),
        ),
    )
    if state == "approved":
        record_event(conn, project, actor, f"launch_{kind}_approved", revision_id=id_, phase=phase)
    # Verify the exact basis at claim/completion instead of canceling unrelated jobs.
    return latest(conn, project, kind)


def _replay(conn: Connection, project: str, key: str, payload: str) -> dict | None:
    row = conn.execute(
        "SELECT payload,result FROM launch_requests WHERE project_id=? AND key=?",
        (project, key),
    ).fetchone()
    if row and row[0] != payload:
        raise DomainError("idempotency_conflict", "Ключ уже использован для другого запроса.")
    return json.loads(row[1]) if row else None


def _remember(conn: Connection, project: str, key: str, payload: str, result: dict) -> None:
    conn.execute(
        "INSERT INTO launch_requests VALUES (?,?,?,?)", (project, key, payload, encode(result))
    )


def _current_feedback(conn: Connection, project: str, revision: str) -> list:
    return [
        {"id": row[0], "author_id": row[1], **json.loads(row[2])}
        for row in conn.execute(
            """SELECT id,actor_id,details FROM membership_events WHERE project_id=?
               AND kind='working_role_feedback' AND json_extract(details,'$.revision_id')=?
               ORDER BY rowid""",
            (project, revision),
        )
    ]


def _visible_feedback(conn: Connection, project: str, revision: str, actor: str) -> list:
    entries = _current_feedback(conn, project, revision)
    if active_role(conn, project, actor) == "teamlead":
        return entries
    return [entry for entry in entries if entry["author_id"] == actor]


def _status(current: dict | None, approved: dict | None, basis: dict | None) -> str:
    if approved and approved["basis"] == basis:
        return "approved"
    if approved:
        return "needs_review"
    return (
        "draft"
        if current and current["basis"] == basis
        else "needs_review"
        if current
        else "missing"
    )


def launch_status(conn: Connection, project: str) -> dict:
    core_data, preliminary, selection, refined, passport = stages(conn, project)
    roles_head = latest(conn, project, "roles")
    lead_approval = latest(conn, project, "roles", state="approved", phase="preliminary")
    refined_approval = latest(conn, project, "roles", state="approved", phase="refined")
    requirements_gap = []
    for code, row in (
        ("preliminary_roles_required", preliminary),
        ("concept_selection_required", selection),
        ("refined_roles_required", refined),
        ("passport_required", passport),
    ):
        if not row:
            requirements_gap.append(code)
    return {
        "preliminary_roles": _status(
            roles_head if roles_head and roles_head["phase"] == "preliminary" else None,
            lead_approval,
            core_data,
        ),
        "has_concepts": latest(conn, project, "concepts") is not None,
        "preliminary_roles_id": preliminary["id"] if preliminary else None,
        "refined_roles_id": refined["id"] if refined else None,
        "passport_id": passport["id"] if passport else None,
        "concepts": _status(
            latest(conn, project, "concepts"),
            latest(conn, project, "concepts", state="approved"),
            stage_basis(conn, project, "concepts"),
        ),
        "refined_roles": _status(
            roles_head if roles_head and roles_head["phase"] == "refined" else None,
            refined_approval,
            stage_basis(conn, project, "roles", "refined"),
        ),
        "passport": _status(
            latest(conn, project, "passport"),
            latest(conn, project, "passport", state="approved"),
            stage_basis(conn, project, "passport"),
        ),
        "selected_concept_id": selection["data"]["selected_id"] if selection else None,
        "approval_needs_review": bool(
            (lead_approval and not preliminary)
            or (refined_approval and not refined)
            or (not selection and latest(conn, project, "concepts", state="approved"))
            or (not passport and latest(conn, project, "passport", state="approved"))
        ),
        "missing_conditions": requirements_gap,
        "ready_for_planning": bool(core_data and not requirements_gap),
    }


def _mentor_decision(row: dict) -> dict:
    """Shared decisions or explicitly delegated drafts, without individual diagnostics."""
    data = row["data"]
    if row["kind"] in {"roles", "passport"}:
        roles = data if row["kind"] == "roles" else data["working_roles"]
        roles.pop("diagnostics", None)
        for person in roles["assignments"]:
            for key in ("evidence_fields", "rationale", "risks"):
                person.pop(key, None)
    if row["kind"] == "concepts" and row["state"] == "approved":
        data["concepts"] = [c for c in data["concepts"] if c["id"] == data.get("selected_id")]
    return row


class LaunchService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def state(self, project: str, kind: str, actor: str) -> dict:
        with self.database.transaction() as repo:
            conn = repo.connection
            mentor = governance_policy.mentor_scope(conn, project, actor)
            preparing = bool(
                mentor
                and (
                    ("concept" if kind == "concepts" else kind) in mentor.actions
                    or (kind == "roles" and "roles_reconfirm" in mentor.actions)
                )
            )
            if mentor and not mentor.team and not preparing:
                raise not_found("Рабочая область")
            active = latest(conn, project, kind, state="approved")
            if mentor and active:
                active = _mentor_decision(active)
            head = active if mentor and not preparing else latest(conn, project, kind)
            if mentor and head:
                head = _mentor_decision(head)
            basis = stage_basis(conn, project, kind, active["phase"] if active else None)
            state = {
                "version": head["version"] if head else 0,
                "draft": head if head and head["state"] == "draft" else None,
                "approved": active,
                "needs_review": bool(active and active["basis"] != basis),
                "draft_needs_review": bool(
                    head
                    and head["state"] == "draft"
                    and head["basis"] != stage_basis(conn, project, kind, head["phase"])
                ),
            }
            if kind == "roles":
                state["feedback"] = (
                    _visible_feedback(conn, project, head["id"], actor)
                    if head and not mentor
                    else []
                )
            return state

    def history(
        self,
        project: str,
        kind: str,
        version: int | None,
        limit: int,
        offset: int,
        actor: str | None = None,
    ):
        with self.database.transaction() as repo:
            conn = repo.connection
            mentor = governance_policy.mentor_scope(conn, project, actor)
            if mentor and not mentor.team:
                raise not_found("Рабочая область")
            if version is not None:
                row = latest(conn, project, kind, version=version)
                if not row or (mentor and row["state"] != "approved"):
                    raise not_found("Редакция")
                if mentor:
                    return _mentor_decision(row)
                if actor and kind == "roles":
                    row["feedback"] = _visible_feedback(conn, project, row["id"], actor)
                return row
            conn.row_factory = Row
            return [
                dict(row)
                for row in conn.execute(
                    """SELECT id,version,state,phase,author_id,created_at,reason
                   FROM launch_versions
                   WHERE project_id=? AND kind=? AND (NOT ? OR state='approved')
                   ORDER BY version DESC LIMIT ? OFFSET ?""",
                    (project, kind, bool(mentor), limit, offset),
                )
            ]

    @staticmethod
    def _roles(conn: Connection, project: str, basis: dict, content: RolesContent) -> dict:
        return content.model_dump(mode="json") | {
            "diagnostics": role_diagnostics(
                content, participants(conn, project), requirements(conn, project, basis)
            )
        }

    def save_roles(self, project: str, actor: str, body: RolesWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            governance_policy.require_preparation(conn, project, actor)
            check_version(body.expected_version, head_version(conn, project, "roles"))
            basis = need_basis(conn, project, "roles", body.phase)
            content = RolesContent.model_validate(
                body.model_dump(exclude={"phase", "expected_version"})
            )
            return _save(
                conn,
                project,
                "roles",
                actor,
                basis,
                self._roles(conn, project, basis, content),
                phase=body.phase,
            )

    @staticmethod
    def _concepts(conn: Connection, project: str, basis: dict, concepts: list[dict]) -> dict:
        reqs, people, event = (
            requirements(conn, project, basis),
            participants(conn, project),
            event_data(conn, project),
        )
        names = set()
        output = []
        for raw in concepts:
            content = Concept.model_validate(
                {k: v for k, v in raw.items() if k not in {"id", "comparison"}}
            )
            key = _normalized(content.name)
            if key in names:
                raise DomainError("duplicate_concept", "Имена альтернатив должны различаться.", 422)
            names.add(key)
            output.append(
                raw
                | {
                    "comparison": compare_concept(
                        content, reqs, people, event, basis["requirements_id"]
                    )
                }
            )
        return {"concepts": output}

    def save_concepts(self, project: str, actor: str, body: ConceptsWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            governance_policy.require_preparation(conn, project, actor)
            check_version(body.expected_version, head_version(conn, project, "concepts"))
            basis = need_basis(conn, project, "concepts")
            ids = set()
            concepts = []
            for item in body.concepts:
                id_ = str(item.id) if item.id else str(uuid4())
                if id_ in ids:
                    raise DomainError("duplicate_concept", "Альтернатива указана дважды.", 422)
                ids.add(id_)
                if (
                    item.id
                    and not conn.execute(
                        """SELECT 1 FROM launch_versions v, json_each(v.data,'$.concepts') AS c
                       WHERE v.project_id=? AND v.kind='concepts'
                       AND json_extract(c.value,'$.id')=? LIMIT 1""",
                        (project, id_),
                    ).fetchone()
                ):
                    raise not_found("Концепция")
                concepts.append(item.model_dump(mode="json") | {"id": id_})
            return _save(
                conn,
                project,
                "concepts",
                actor,
                basis,
                self._concepts(conn, project, basis, concepts),
            )

    @staticmethod
    def _passport(
        conn: Connection, project: str, source: dict, detail: dict, project_data: dict
    ) -> dict:
        _, _, selected, roles, _ = stages(conn, project)
        reqs = requirements(conn, project, source)
        concept = next(
            c for c in selected["data"]["concepts"] if c["id"] == selected["data"]["selected_id"]
        )
        goals = list(
            dict.fromkeys([concept["value"], *(f["goal"] for f in concept["mvp"] if f["goal"])])
        )
        criteria = detail["success_criteria"]
        if any(c["goal"] is not None and c["goal"] not in goals for c in criteria):
            raise DomainError(
                "unknown_project_goal", "Критерий должен ссылаться на цель концепции.", 422
            )
        _references([c["requirement_id"] for c in criteria if c["requirement_id"]], reqs)
        mandatory = {id_ for id_, r in reqs.items() if r["mandatory"]}
        if mandatory - {c["requirement_id"] for c in criteria}:
            raise DomainError(
                "success_criteria_missing", "Задайте проверки для обязательных требований.", 422
            )
        return {
            **detail,
            "project_name": project_data["name"],
            "event": event_data(conn, project),
            "confirmed_roster": list(participants(conn, project)),
            "requirements": list(reqs.values()),
            "working_roles": roles["data"],
            "concept": concept,
            "partial": bool(selected["data"].get("partial")),
            "concept_coverage_gaps": selected["data"].get("coverage_gaps", []),
            "goals": goals,
            "mandatory_deliverables": [
                r["id"] for r in reqs.values() if r["mandatory"] and r["category"] == "deliverable"
            ],
        }

    def save_passport(self, project: str, actor: str, body: PassportWrite) -> dict:
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            governance_policy.require_preparation(conn, project, actor)
            check_version(body.expected_version, head_version(conn, project, "passport"))
            basis = need_basis(conn, project, "passport")
            detail = body.model_dump(mode="json", exclude={"expected_version"})
            return _save(
                conn,
                project,
                "passport",
                actor,
                basis,
                self._passport(conn, project, basis, detail, require(repo, "projects", project)),
            )

    def decide(
        self,
        project: str,
        kind: str,
        actor: str,
        key: str,
        body: Decision | ConceptDecision,
        concept_id: str | None = None,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        parameters = body.model_dump(mode="json")
        if not parameters.get("accepted_gap_ids"):
            parameters.pop("accepted_gap_ids", None)
        payload = encode({"kind": kind, "concept_id": concept_id} | parameters)
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None:
                governance_policy.require_direct(conn, project, actor)
            replay = _replay(conn, project, key, payload)
            if replay is not None:
                return replay
            head = latest(conn, project, kind)
            check_version(body.expected_version, head["version"] if head else 0)
            if not head or (head["state"] != "draft" and kind != "concepts"):
                raise DomainError("draft_required", "Сначала сохраните черновик.")
            basis = need_basis(conn, project, kind, head["phase"])
            if basis != head["basis"]:
                raise DomainError("launch_draft_stale", "Обновите черновик по актуальным данным.")
            data = head["data"]
            if kind == "concepts":
                chosen = next(
                    (option for option in data["concepts"] if option["id"] == concept_id), None
                )
                if chosen is None:
                    raise not_found("Концепция")
                comparison = chosen["comparison"]
                gaps = comparison.get("coverage_gaps", [])
                missing = set(comparison["missing_mandatory"])
                if missing != {gap["requirement_id"] for gap in gaps}:
                    raise DomainError(
                        "mandatory_uncovered",
                        "Укажите причины и последствия пропуска обязательных требований.",
                        422,
                    )
                accepted = body.accepted_gap_ids if isinstance(body, ConceptDecision) else []
                data = data | {
                    "partial": bool(missing),
                    "coverage_gaps": accept_gaps(
                        gaps, accepted, head, actor, body.reason, datetime.now(UTC)
                    ),
                    "selected_id": concept_id,
                    "declined_ids": [c["id"] for c in data["concepts"] if c["id"] != concept_id],
                }
            if (
                kind == "passport"
                and not own_project(conn, project)
                and EventDetails.model_validate(event_data(conn, project)).missing_fields()
            ):
                raise DomainError("event_incomplete", "Заполните параметры мероприятия.", 422)
            if (
                kind == "roles"
                and head["phase"] == "refined"
                and data["diagnostics"]["unassigned_members"]
            ):
                raise DomainError(
                    "roles_unassigned", "Назначьте роли всем активным участникам.", 422
                )
            result = _save(
                conn, project, kind, actor, basis, data, "approved", head["phase"], body.reason
            )
            _remember(conn, project, key, payload, result)
            return result

    def reconfirm(
        self,
        project: str,
        actor: str,
        key: str,
        body: Decision,
        *,
        governance_repo: Repository | None = None,
    ) -> dict:
        payload = encode({"action": "reconfirm"} | body.model_dump())
        transaction = (
            nullcontext(governance_repo)
            if governance_repo
            else self.database.transaction(write=True)
        )
        with transaction as repo:
            conn = repo.connection
            if governance_repo is None:
                governance_policy.require_direct(conn, project, actor)
            replay = _replay(conn, project, key, payload)
            if replay is not None:
                return replay
            head = latest(conn, project, "roles")
            check_version(body.expected_version, head["version"] if head else 0)
            if not head or head["state"] == "draft":
                raise DomainError("roles_draft_pending", "Рассмотрите текущий черновик ролей.")
            basis = need_basis(conn, project, "roles", "refined")
            current = latest(conn, project, "roles", state="approved")
            content = RolesContent.model_validate(
                {k: v for k, v in current["data"].items() if k != "diagnostics"}
            )
            data = self._roles(conn, project, basis, content)
            if data["diagnostics"]["unassigned_members"]:
                raise DomainError(
                    "roles_unassigned", "Назначьте роли всем активным участникам.", 422
                )
            result = _save(
                conn, project, "roles", actor, basis, data, "approved", "refined", body.reason
            )
            _remember(conn, project, key, payload, result)
            return result

    def feedback(self, project: str, actor: str, key: str, body: Feedback) -> dict:
        payload = encode({"action": "feedback", "actor": actor} | body.model_dump())
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            role = active_role(conn, project, actor)
            if role is None:
                raise not_found("Проект")
            if role == "mentor":
                raise forbidden()
            replay = _replay(conn, project, key, payload)
            if replay:
                return replay
            head = latest(conn, project, "roles")
            check_version(body.expected_version, head["version"] if head else 0)
            if not head or head["basis"] != need_basis(conn, project, "roles", head["phase"]):
                raise DomainError("launch_draft_stale", "Нет актуального распределения.")
            member = conn.execute(
                "SELECT id FROM project_memberships WHERE project_id=? AND user_id=?",
                (project, actor),
            ).fetchone()[0]
            if not any(a["membership_id"] == member for a in head["data"]["assignments"]):
                raise forbidden()
            record_event(
                conn,
                project,
                actor,
                "working_role_feedback",
                revision_id=head["id"],
                membership_id=member,
                feedback_kind=body.kind,
                reason=body.reason,
                created_at=now(),
            )
            result = _current_feedback(conn, project, head["id"])[-1]
            _remember(conn, project, key, payload, result)
            return result


def apply_launch(
    conn: Connection,
    project: str,
    actor: str,
    operation: str,
    result: dict,
    expected: int,
    replace_draft: bool,
) -> str:
    kind = "concepts" if operation == "concept_generation" else "roles"
    phase = (
        None
        if kind == "concepts"
        else "refined"
        if operation == "role_refinement"
        else "preliminary"
    )
    head = latest(conn, project, kind)
    check_version(expected, head["version"] if head else 0)
    basis = need_basis(conn, project, kind, phase)
    if kind == "roles":
        if head and head["state"] == "draft" and not replace_draft:
            raise DomainError("confirm_draft_replace", "Подтвердите замену черновика.")
        data = LaunchService._roles(
            conn,
            project,
            basis,
            RolesContent.model_validate({k: v for k, v in result.items() if k != "diagnostics"}),
        )
    else:
        previous = head["data"]["concepts"] if head and head["basis"] == basis else []
        if head and head["state"] == "draft" and head["basis"] != basis and not replace_draft:
            raise DomainError("confirm_draft_replace", "Сначала обновите прежние альтернативы.")
        names = {_normalized(entry["name"]) for entry in previous}
        added = [
            entry | {"id": str(uuid4())}
            for entry in result["concepts"]
            if _normalized(entry["name"]) not in names
        ]
        if not added:
            raise DomainError("proposal_empty", "Нет новых альтернатив.")
        if len(previous) + len(added) > 15:
            raise DomainError("concept_limit", "Сократите список до 15 альтернатив.", 422)
        data = LaunchService._concepts(conn, project, basis, previous + added)
    return _save(
        conn, project, kind, actor, basis, data, phase=phase, reason="Черновик из предложения Hako."
    )["id"]
