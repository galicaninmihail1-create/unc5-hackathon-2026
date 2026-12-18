"""Human authorization of project decisions and delegation of limited authority."""

import hashlib
import json
from dataclasses import asdict
from sqlite3 import Row
from time import time
from uuid import uuid4

from pydantic import ValidationError

from backend.api.case_models import ApproveRequirements
from backend.api.defense_models import (
    ActualResultWrite,
    DefenseAttestation,
    DefenseFormatWrite,
    DefenseSubmission,
    ProjectArchiveWrite,
    ProjectOutcomeWrite,
    ReadinessStatement,
)
from backend.api.external_processing_models import ExternalOperationChoice, ExternalProjectChoice
from backend.api.governance_models import (
    GovernanceCalendarReplan,
    GovernanceGrant,
    GovernanceModeChange,
    GovernanceProblemMerge,
    GovernanceRecipient,
    GovernanceReplan,
    GovernanceResponsibility,
    GovernanceReviewer,
    GovernanceRevoke,
    GovernanceRouteReplan,
    ReviewResponsibility,
)
from backend.api.launch_models import ConceptDecision, Decision
from backend.api.lobby_models import ConfirmTeam
from backend.api.plan_models import ApprovePlan
from backend.api.technical_models import TechnicalApproval
from backend.api.verification_models import MilestoneWrite, RequirementDecisionWrite
from backend.database.defense import project_archived, project_completed
from backend.database.governance import installed, own_project
from backend.database.guests import is_guest
from backend.database.hako import stale_jobs
from backend.database.launch import latest
from backend.database.lobby import lobby_revision
from backend.database.membership import record_event
from backend.database.planning import basis, plan_version
from backend.database.store import Repository, encode
from backend.services import closed_work, outcome_events
from backend.services import governance_policy as policy
from backend.services.errors import DomainError, not_found

PAYLOADS = {
    "mode": GovernanceModeChange,
    "delegate": GovernanceGrant,
    "revoke_delegation": GovernanceRevoke,
    "ownership": GovernanceRecipient,
    "responsibility": GovernanceResponsibility,
    "replan": GovernanceReplan,
    "external_transfer": ExternalProjectChoice,
    "external_dialogue_transfer": ExternalProjectChoice,
    "declare_readiness": ReadinessStatement,
    "record_defense": DefenseAttestation,
    "record_result": ActualResultWrite,
    "defense_format": DefenseFormatWrite,
    "submit_project": DefenseSubmission,
    "finalize_project": ProjectOutcomeWrite,
    "archive_project": ProjectArchiveWrite,
    "requirements": ApproveRequirements,
    "concept": ConceptDecision,
    "roles": Decision,
    "roles_reconfirm": Decision,
    "passport": Decision,
    "architecture": TechnicalApproval,
    "plan": ApprovePlan,
    "appoint_reviewer": GovernanceReviewer,
    "merge_problem": GovernanceProblemMerge,
}


def _one(conn, sql, args):
    with_cursor = conn.cursor()
    with_cursor.row_factory = Row
    return with_cursor.execute(sql, args).fetchone()


def _member(conn, project, member, roles):
    row = conn.execute(
        """SELECT m.user_id,m.role,coalesce(e.version,0) FROM project_memberships m
           LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE m.project_id=? AND m.id=? AND m.state='active'""",
        (project, member),
    ).fetchone()
    if row is None or row[1] not in roles:
        raise not_found("Участник")
    return row


# These are phases of existing human decisions. Keep their DTOs and CAS checks.
PHASES = {
    ("roles", "roster"): (ConfirmTeam, None),
    ("requirements", "verification"): (RequirementDecisionWrite, "requirement_id"),
    ("plan", "milestone"): (MilestoneWrite, "milestone_id"),
    ("archive_project", "restore"): (ProjectArchiveWrite, None),
}


def _normalized(kind, payload):
    extra = {}
    parameters = dict(payload)
    try:
        anchor = {"concept": "concept_id", "architecture": "resource_id"}.get(kind)
        model_type = PAYLOADS[kind]
        field = parameters.get("field")
        if isinstance(field, str) and (kind, field) in PHASES:
            model_type, anchor = PHASES[kind, field]
            extra["field"] = parameters.pop("field")
        if anchor:
            from uuid import UUID

            extra[anchor] = str(UUID(str(parameters.pop(anchor))))
        if (
            kind in {"external_transfer", "external_dialogue_transfer"}
            and "operation" in parameters
        ):
            if (kind == "external_dialogue_transfer") != (
                parameters["operation"] == "conversation"
            ):
                raise ValueError
            model_type = ExternalOperationChoice
        if kind == "responsibility" and field == "reviewer":
            model_type = ReviewResponsibility
        if kind == "replan" and parameters.get("field") == "calendar":
            model_type = GovernanceCalendarReplan
        if kind == "replan" and parameters.get("field") == "route":
            model_type = GovernanceRouteReplan
        model = model_type.model_validate(parameters)
    except (ValidationError, ValueError, KeyError):
        raise DomainError(
            "invalid_governance_payload", "Проверьте параметры решения.", 422
        ) from None
    if kind in {"merge_problem", "external_transfer", "external_dialogue_transfer"} or (
        kind == "replan" and model.field == "route"
    ):
        from backend.ai.hako_context import check_material

        check_material(model.reason)
    return model.model_dump(mode="json") | extra


def _proposal(conn, project, proposal):
    row = _one(
        conn, "SELECT * FROM governance_proposals WHERE project_id=? AND id=?", (project, proposal)
    )
    if row is None:
        raise not_found("Предложение проекта")
    return row


def _key(conn, project, actor, key, command):
    digest = hashlib.sha256(encode(command).encode()).hexdigest()
    prior = conn.execute(
        """SELECT digest,resource_id FROM governance_commands
           WHERE project_id=? AND actor_id=? AND request_key=?""",
        (project, actor, key),
    ).fetchone()
    if prior and prior[0] != digest:
        raise DomainError("idempotency_conflict", "Ключ связан с другой операцией.")
    return digest, prior[1] if prior else None


def _remember(conn, project, actor, key, digest, resource):
    conn.execute(
        "INSERT INTO governance_commands VALUES (?,?,?,?,?)",
        (project, actor, key, digest, resource),
    )


def _electorate(conn, project, kind, payload):
    team = policy.participants(conn, project)
    if kind == "appoint_reviewer":
        from backend.services.discussion_disputes import independent_electorate

        eligible = independent_electorate(
            conn, project, payload["dispute_id"], payload["recipient_id"]
        )
        return {member: epoch for member, epoch in team.items() if member in eligible}
    return team


def _decision_source(conn, project, kind, payload):
    if kind in closed_work.WORK_DECISIONS and project_completed(conn, project):
        raise DomainError("project_completed", "Рабочий этап проекта завершён.")
    if kind == "roles" and payload.get("field") == "roster":
        return lobby_revision(conn, project)
    if kind in {"requirements", "plan"} and payload.get("field") in {"verification", "milestone"}:
        # Capture references, never the contents of evidence or private attachments.
        from backend.services.milestone_verification import history_rows
        from backend.services.verification import requirement_history, verification_context

        revision, _, tasks = verification_context(conn, project)
        if kind == "requirements":
            prior = requirement_history(conn, project, payload["requirement_id"], 1)
            ids = [p["task_id"] for p in payload["proofs"]]
        else:
            prior = history_rows(conn, project, payload["milestone_id"], 1, 0)
            ids = [t["task_id"] for t in payload["tasks"]]
        return [
            revision,
            prior[0]["id"] if prior else None,
            [[key, tasks[key]["version"]] for key in ids if key in tasks],
        ]
    if kind in outcome_events.EVENTS | {"submit_project"}:
        return outcome_events.source(conn, project, kind, payload)
    if kind == "defense_format":
        from backend.services import defense_format

        return defense_format.source(conn, project, payload)
    if kind == "replan" and payload.get("field") == "route":
        from backend.services import replanning

        return replanning.fingerprint(conn, project)
    if kind == "merge_problem":
        from backend.services import problem_merges

        return problem_merges.source(conn, project, payload)
    if kind in {"finalize_project", "archive_project"}:
        from backend.services import epilogue

        snapshot = epilogue.current(conn, project)
        return [snapshot["basis"], snapshot["archive_version"]]
    if kind in {"plan", "responsibility", "replan"}:
        draft = plan_version(conn, project, state="draft")
        current = plan_version(conn, project, state="approved")
        assignment = None
        if task := payload.get("task_id"):
            assignment = conn.execute(
                """SELECT a.version,a.membership_id,json_extract(t.data,'$.version'),
                          json_extract(t.data,'$.status') FROM tasks t
                   LEFT JOIN task_assignments a ON a.task_id=t.id
                   WHERE t.id=? AND t.project_id=?""",
                (task, project),
            ).fetchone()
        if kind == "replan" and payload.get("field") == "calendar":
            assignment = conn.execute(
                """SELECT t.id,json_extract(t.data,'$.version'),a.version,a.membership_id
                   FROM plan_tasks pt JOIN tasks t ON t.id=pt.task_id
                   LEFT JOIN task_assignments a ON a.task_id=t.id
                   WHERE pt.project_id=? ORDER BY t.id""",
                (project,),
            ).fetchall()
        return [draft and draft["id"], current and current["id"], basis(conn, project), assignment]
    if kind in {"concept", "roles", "roles_reconfirm", "passport"}:
        lookup = {"concept": "concepts", "roles_reconfirm": "roles"}.get(kind, kind)
        head = latest(conn, project, lookup)
        return [head and head["id"], basis(conn, project)]
    if kind in {"external_transfer", "external_dialogue_transfer"}:
        if "operation" in payload:
            return conn.execute(
                "SELECT version FROM external_processing_consents WHERE project_id=? "
                "AND scope='operation_project' AND subject_id=?",
                (project, payload["operation"]),
            ).fetchone()
        scope = "project" if kind == "external_transfer" else "dialogue_project"
        return conn.execute(
            "SELECT version FROM external_processing_consents WHERE project_id=? AND scope=?",
            (project, scope),
        ).fetchone()
    if kind == "requirements":
        return conn.execute(
            """SELECT id,case_version_id FROM requirement_revisions
               WHERE project_id=? ORDER BY rowid DESC LIMIT 1""",
            (project,),
        ).fetchone()
    if kind == "architecture":
        return conn.execute(
            """SELECT id,version FROM technical_revisions
               WHERE project_id=? AND resource_id=? ORDER BY version DESC LIMIT 1""",
            (project, payload["resource_id"]),
        ).fetchone()
    if kind == "appoint_reviewer":
        from backend.services.discussion_disputes import collective_version

        return collective_version(conn, project, payload["dispute_id"], payload["recipient_id"])
    if kind == "revoke_delegation":
        return conn.execute(
            "SELECT version FROM governance_delegations WHERE id=? AND project_id=?",
            (payload["delegation_id"], project),
        ).fetchone()
    return None


def _basis(conn, project, kind, payload, now):
    state = policy.read(conn, project, now)
    data = asdict(state)
    data["actions"] = sorted(state.actions)
    # The complete electorate is fingerprinted even for a restricted case election.
    data["team"] = policy.participants(conn, project)
    data["eligible"] = _electorate(conn, project, kind, payload)
    data["source"] = _decision_source(conn, project, kind, payload)
    if kind == "responsibility" and payload.get("reviewer_membership_id"):
        data["reviewer"] = tuple(
            _member(
                conn, project, payload["reviewer_membership_id"], {"mentor", "member", "teamlead"}
            )
        )
    if kind in {"delegate", "ownership", "appoint_reviewer"}:
        roles = {"mentor"} if kind == "delegate" else {"member", "teamlead", "mentor"}
        data["recipient"] = tuple(_member(conn, project, payload["recipient_id"], roles))
    # Row factories are local to legacy domain methods called by governance.
    return json.dumps(
        data,
        sort_keys=True,
        ensure_ascii=False,
        default=lambda value: list(value) if isinstance(value, Row) else str(value),
    )


def _still_current(conn, row, now):
    try:
        current = _basis(conn, row["project_id"], row["kind"], json.loads(row["payload"]), now)
    except DomainError:
        return False
    return current == row["basis"]


def _consent_targets(conn, project, kind, payload):
    if kind == "replan" and payload.get("field") == "route":
        from backend.services import replanning

        return replanning.required_acceptance(conn, project, payload)
    if kind == "replan" and payload.get("field") == "calendar":
        row = conn.execute(
            "SELECT membership_id FROM task_assignments "
            "WHERE project_id=? AND task_id=? AND ended=0",
            (project, payload["task_id"]),
        ).fetchone()
        if row is None:
            raise not_found("Назначение задачи")
        return {row[0]}
    if kind == "responsibility" and payload.get("field") == "reviewer":
        # R-02 assigns review by the same human authority that approves the plan.
        # This command never changes the executor's responsibility.
        return set()
    if kind in {"responsibility", "replan", "ownership"}:
        return {payload["recipient_id"]}
    if kind == "mode" and payload["leader_id"]:
        return {payload["leader_id"]}
    if (kind, payload.get("field")) in PHASES:
        return set()
    if kind == "plan":
        draft = plan_version(conn, project, state="draft")
        if draft and draft["version"] == payload["expected_version"]:
            return {
                member
                for task in draft["data"]["tasks"]
                for member in [
                    task["assignee_membership_id"],
                    *task["additional_assignee_membership_ids"],
                ]
            }
    if kind in {"roles", "roles_reconfirm"}:
        head = latest(conn, project, "roles")
        if head and head["version"] == payload["expected_version"]:
            return {entry["membership_id"] for entry in head["data"]["assignments"]}
    return set()


def _counts(conn, proposal):
    rows = conn.execute(
        "SELECT vote,count(*) FROM governance_ballots WHERE proposal_id=? GROUP BY vote",
        (proposal,),
    )
    counts = dict(rows)
    total = sum(counts.values())
    voted = total - counts.get(None, 0)
    return counts, total, voted


def _case_visible(conn, row, member, actor):
    if row["kind"] == "practice_window":
        return json.loads(row["basis"])["eligible"].get(member, -1) == policy.participants(
            conn, row["project_id"]
        ).get(member)
    if row["kind"] != "appoint_reviewer" or row["author_id"] == actor:
        return True
    original = json.loads(row["basis"])["eligible"].get(member)
    if original is None:
        return False
    payload = json.loads(row["payload"])
    try:
        return _electorate(conn, row["project_id"], row["kind"], payload).get(member) == original
    except DomainError:
        return False


def _view(conn, row, member, actor, now):
    if not _case_visible(conn, row, member, actor):
        raise not_found("Предложение проекта")
    counts, total, voted = _counts(conn, row["id"])
    ballot = conn.execute(
        "SELECT vote FROM governance_ballots WHERE proposal_id=? AND member_id=?",
        (row["id"], member),
    ).fetchone()
    consent = conn.execute(
        "SELECT accepted_at FROM governance_consents WHERE proposal_id=? AND member_id=?",
        (row["id"], member),
    ).fetchone()
    status = row["status"]
    actions = []
    if status == "pending":
        if not _still_current(conn, row, now):
            status = "stale"
        else:
            if ballot is not None and row["collective"] and now < row["deadline"]:
                actions.append("vote")
            if consent is not None and consent[0] is None:
                actions.extend(["accept_responsibility", "decline_responsibility"])
            if (ballot is not None or actor == row["author_id"]) and (
                voted == total or now >= row["deadline"] or not row["collective"]
            ):
                actions.append("finalize")
    payload = json.loads(row["payload"])
    if row["kind"] == "defense_format":
        from backend.services import defense_format

        if status == "accepted":
            if defense_format.current(conn, row["project_id"])["decision_id"] != row["id"]:
                payload = {}
        elif status != "pending" or ballot is None:
            payload = {}
    if row["kind"] == "practice_window" and status != "pending":
        payload = {}
    if row["kind"] == "appoint_reviewer" and row["author_id"] != actor:
        payload = {"recipient_id": payload["recipient_id"]}
    return {
        "proposal_id": row["id"],
        "version": row["version"],
        "status": status,
        "decision_kind": row["kind"],
        "payload": payload,
        "eligible_count": total,
        "quorum": (2 * total + 2) // 3 if row["collective"] else 1,
        "required_yes": total // 2 + 1 if row["collective"] else 1,
        "yes": counts.get("yes", 0),
        "no": counts.get("no", 0),
        "abstain": counts.get("abstain", 0),
        "vote": ballot[0] if ballot else None,
        "deadline_at": row["deadline"],
        "urgency_reason": (
            row["urgency_reason"]
            if row["kind"] != "appoint_reviewer" or row["author_id"] == actor
            else None
        ),
        "result_ref": row["result_ref"] if row["kind"] != "appoint_reviewer" else None,
        "error_code": row["error_code"],
        "allowed_actions": actions,
    }


def _deadline(conn, project, requested, urgent, now):
    from backend.services.launch import event_data

    hackathon = not own_project(conn, project) and bool(
        event_data(conn, project).get("submission_deadline")
    )
    maximum = (300 if urgent else 900) if hackathon else 86400
    deadline = int(requested.timestamp()) if requested else now + maximum
    if not now < deadline <= now + maximum or (urgent and not hackathon):
        raise DomainError(
            "invalid_governance_deadline", "Укажите допустимый срок голосования.", 422
        )
    return deadline


def _state_change(conn, project, state, mode, *, owner=None):
    conn.execute(
        """INSERT INTO project_governance VALUES (?,?,?,?)
           ON CONFLICT(project_id) DO UPDATE SET owner_id=excluded.owner_id,
               mode=excluded.mode,version=excluded.version""",
        (project, owner or state.owner, mode, state.version + 1),
    )
    stale_jobs(conn, project, time())


def _grant_status(conn, row, now):
    if row["revoked_at"] is not None:
        return "revoked"
    if row["expires_at"] <= now:
        return "expired"
    try:
        _, _, epoch = _member(conn, row["project_id"], row["recipient_id"], {"mentor"})
    except DomainError:
        return "stale"
    if epoch != row["membership_epoch"]:
        return "stale"
    return "active" if row["accepted_at"] is not None else "offered"


def _grant(conn, project, identifier):
    row = _one(
        conn,
        """SELECT d.*,p.author_id,p.collective FROM governance_delegations d
                 JOIN governance_proposals p ON p.id=d.proposal_id
                 WHERE d.project_id=? AND d.id=?""",
        (project, identifier),
    )
    if row is None:
        raise not_found("Полномочие")
    return row


def _grant_view(conn, row, member, actor, now):
    status = _grant_status(conn, row, now)
    is_recipient = member == row["recipient_id"]
    state = policy.read(conn, row["project_id"], now)
    if not (is_recipient or actor == row["author_id"] or member == state.leader):
        raise not_found("Полномочие")
    actions = []
    if status == "offered" and is_recipient:
        actions.append("accept")
    if status in {"offered", "active"} and (
        is_recipient
        or (
            not row["collective"]
            and actor == row["author_id"]
            and member == state.leader
            and state.mode in {"solo", "teamlead"}
        )
    ):
        actions.append("revoke")
    return {
        "delegation_id": row["id"],
        "proposal_id": row["proposal_id"],
        "scope": row["scope"],
        "recipient_id": row["recipient_id"],
        "actions": json.loads(row["actions"]),
        "reason": row["reason"],
        "status": status,
        "expires_at": row["expires_at"],
        "version": row["version"],
        "allowed_actions": actions,
    }


class GovernanceService:
    def __init__(self, database, cases, launch, planning, technical, lobby, milestones):
        self.database = database
        self.cases = cases
        self.launch = launch
        self.planning = planning
        self.technical = technical
        self.lobby = lobby
        self.milestones = milestones
        self.clock = time

    def _session(self, conn, project, actor, token):
        if token is not None:
            from backend.services.auth import unauthenticated, user_for_session

            if user_for_session(conn, token).id != actor:
                raise unauthenticated()
        return policy.identity(conn, project, actor)

    def state(self, project, actor, token):
        with self.database.transaction() as repo:
            conn = repo.connection
            member, role, _ = self._session(conn, project, actor, token)
            state = policy.read(conn, project, int(self.clock()))
            return {
                "mode": state.mode,
                "owner_id": state.owner,
                "coordinator_id": state.coordinator
                or (state.leader if state.mode in {"solo", "teamlead"} else None),
                "version": state.version,
                "project_kind": "own" if own_project(conn, project) else "hackathon",
                "eligible_count": len(policy.participants(conn, project)),
                "allowed_actions": ["propose"]
                if role in {"member", "teamlead"} or member == state.coordinator
                else [],
            }

    def list(self, project, actor, token, limit, offset):
        with self.database.transaction() as repo:
            conn = repo.connection
            member, role, _ = self._session(conn, project, actor, token)
            now = int(self.clock())
            state = policy.read(conn, project, now)
            if role == "mentor" and state.coordinator != member:
                return []
            rows = conn.execute(
                """SELECT id FROM governance_proposals p WHERE p.project_id=?
                   AND (p.kind<>'practice_window' OR EXISTS (
                        SELECT 1 FROM json_each(p.basis,'$.eligible') j
                        WHERE j.key=? AND j.value=coalesce((
                           SELECT version FROM sync_membership_epochs WHERE membership_id=j.key
                        ),0)
                   ))
                   AND (? OR json_extract(p.basis,'$.version')=?) AND (
                    p.author_id=? OR EXISTS (SELECT 1 FROM governance_ballots b
                                             WHERE b.proposal_id=p.id AND b.member_id=?)
                    OR EXISTS (SELECT 1 FROM governance_consents c
                               WHERE c.proposal_id=p.id AND c.member_id=?)
                    OR (? AND p.kind<>'appoint_reviewer'))
                   ORDER BY p.rowid DESC LIMIT ? OFFSET ?""",
                (
                    project,
                    member,
                    role != "mentor",
                    state.version,
                    actor,
                    member,
                    member,
                    role in {"member", "teamlead"},
                    limit,
                    offset,
                ),
            ).fetchall()
            return [
                _view(conn, _proposal(conn, project, row[0]), member, actor, now) for row in rows
            ]

    def _visible_proposal(self, conn, row, member, role, actor):
        if role in {"member", "teamlead"}:
            return
        if role == "mentor":
            state = policy.read(conn, row["project_id"], int(self.clock()))
            if state.coordinator != member or json.loads(row["basis"])["version"] != state.version:
                raise not_found("Предложение проекта")
        if row["author_id"] == actor:
            return
        if (
            conn.execute(
                "SELECT 1 FROM governance_consents WHERE proposal_id=? AND member_id=?",
                (row["id"], member),
            ).fetchone()
            is None
        ):
            raise not_found("Предложение проекта")

    def get(self, project, actor, token, proposal):
        with self.database.transaction() as repo:
            conn = repo.connection
            member, role, _ = self._session(conn, project, actor, token)
            row = _proposal(conn, project, proposal)
            self._visible_proposal(conn, row, member, role, actor)
            return _view(conn, row, member, actor, int(self.clock()))

    def propose(self, project, actor, token, key, body):
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            member, role, _ = self._session(conn, project, actor, token)
            now = int(self.clock())
            state = policy.read(conn, project, now)
            kind = body.decision_kind
            payload = _normalized(kind, body.payload)
            phase = (kind, payload.get("field"))
            if role == "mentor" and (
                member != state.coordinator
                or phase in PHASES
                or kind in outcome_events.COMMANDS | {"defense_format"}
            ):
                raise DomainError("governance_forbidden", "Недоступно предложение.", 403)
            if kind in outcome_events.COMMANDS:
                outcome_events.validate_materials(conn, project, payload)
            digest, earlier = _key(
                conn, project, actor, key, ["propose", body.model_dump(mode="json")]
            )
            if earlier:
                row = _proposal(conn, project, earlier)
                self._visible_proposal(conn, row, member, role, actor)
                return _view(conn, row, member, actor, now)
            if project_archived(conn, project) and phase != ("archive_project", "restore"):
                raise DomainError("project_archived", "Проект доступен только для чтения.")
            if body.expected_version != state.version:
                raise DomainError("version_conflict", "Режим управления изменился.")
            collective = policy.requires_collective(state, kind)
            if phase in PHASES and state.mode in {"collective", "delegated"}:
                collective = True
            if phase == ("archive_project", "restore") and (
                state.leader or not project_archived(conn, project)
            ):
                raise DomainError("restore_unavailable", "Проверьте состояние архива и полномочия.")
            if kind == "mode" and payload["mode"] == "collective" and state.mode != "solo":
                collective = True
            if kind == "responsibility" and payload.get("field") == "reviewer":
                if role == "mentor" and member == payload["reviewer_membership_id"]:
                    raise DomainError(
                        "governance_forbidden", "Нельзя расширить собственную область.", 403
                    )
                if state.mode == "delegated" and "responsibility" not in state.actions:
                    collective = True
            if kind == "delegate" and payload["scope"] == "coordinator":
                collective = True
            if kind == "ownership" and actor != state.owner:
                raise DomainError("governance_forbidden", "Передачу инициирует владелец.", 403)
            if kind == "appoint_reviewer":
                from backend.services.discussion_disputes import can_propose_collective

                old_factory = conn.row_factory
                try:
                    can_propose_collective(conn, project, actor, payload["dispute_id"])
                finally:
                    conn.row_factory = old_factory
            if not collective and (
                (state.mode == "solo" and actor != state.owner)
                or (state.mode == "teamlead" and member != state.leader)
                or (state.mode == "delegated" and member != state.coordinator)
            ):
                raise DomainError("governance_forbidden", "Нет полномочий на решение.", 403)
            electorate = _electorate(conn, project, kind, payload) if collective else {member: 0}
            if not electorate:
                raise DomainError("no_eligible_voters", "Нет независимых участников для решения.")
            deadline = _deadline(conn, project, body.deadline_at, body.urgency_reason, now)
            if kind == "delegate":
                self._validate_grant(conn, project, payload, deadline if collective else now, now)
            if kind == "revoke_delegation":
                grant = _grant(conn, project, payload["delegation_id"])
                if not collective and (grant["author_id"] != actor or grant["collective"]):
                    raise DomainError("governance_forbidden", "Требуется коллективный отзыв.", 403)
            if kind in {"ownership", "responsibility", "replan"} and "recipient_id" in payload:
                _member(conn, project, payload["recipient_id"], {"member", "teamlead"})
            required = _consent_targets(conn, project, kind, payload)
            for target in required:
                _member(conn, project, target, {"member", "teamlead"})
            fingerprint = _basis(conn, project, kind, payload, now)
            proposal = str(uuid4())
            conn.execute(
                """INSERT INTO governance_proposals
                   (id,project_id,author_id,kind,payload,basis,status,deadline,collective,urgency_reason)
                   VALUES (?,?,?,?,?,?,'pending',?,?,?)""",
                (
                    proposal,
                    project,
                    actor,
                    kind,
                    encode(payload),
                    fingerprint,
                    deadline,
                    collective,
                    body.urgency_reason,
                ),
            )
            conn.executemany(
                "INSERT INTO governance_ballots VALUES (?,?,?)",
                [(proposal, target, None if collective else "yes") for target in electorate],
            )
            conn.executemany(
                "INSERT INTO governance_consents VALUES (?,?,NULL)",
                [(proposal, target) for target in required],
            )
            _remember(conn, project, actor, key, digest, proposal)
            row = _proposal(conn, project, proposal)
            if not collective:
                self._finish(repo, row, now)
            return _view(conn, _proposal(conn, project, proposal), member, actor, now)

    @staticmethod
    def _validate_grant(conn, project, payload, deadline, now):
        model = GovernanceGrant.model_validate(payload)
        _member(conn, project, payload["recipient_id"], {"mentor"})
        expires = int(model.expires_at.timestamp())
        required_until = deadline if deadline > now else now
        if expires <= required_until or (model.scope == "coordinator") != bool(model.actions):
            raise DomainError("invalid_delegation", "Проверьте область, действия и срок.", 422)

    def act(self, project, actor, token, key, proposal, expected, action, vote=None):
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            member, role, _ = self._session(conn, project, actor, token)
            now = int(self.clock())
            row = _proposal(conn, project, proposal)
            self._visible_proposal(conn, row, member, role, actor)
            if project_archived(conn, project) and not (
                row["kind"] == "archive_project"
                and json.loads(row["payload"]).get("field") == "restore"
            ):
                raise DomainError("project_archived", "Проект доступен только для чтения.")
            view = _view(conn, row, member, actor, now)
            digest, earlier = _key(conn, project, actor, key, [proposal, expected, action, vote])
            if earlier:
                return view
            if (
                action == "finalize"
                and "finalize" not in view["allowed_actions"]
                and view["status"] in {"accepted", "blocked", "rejected"}
                and (role in {"member", "teamlead"} or actor == row["author_id"])
            ):
                return view
            if row["version"] != expected or view["status"] != "pending":
                raise DomainError("version_conflict", "Решение или основания изменились.")
            if action not in view["allowed_actions"]:
                raise DomainError("governance_action_unavailable", "Действие недоступно.", 403)
            if action == "vote":
                conn.execute(
                    "UPDATE governance_ballots SET vote=? WHERE proposal_id=? AND member_id=?",
                    (vote, proposal, member),
                )
            elif action == "decline_responsibility":
                conn.execute(
                    """UPDATE governance_proposals SET status='rejected',version=version+1,
                       error_code='responsibility_declined' WHERE id=? AND status='pending'""",
                    (proposal,),
                )
                _remember(conn, project, actor, key, digest, proposal)
                record_event(conn, project, actor, "governance_decision_changed", status="rejected")
                return _view(conn, _proposal(conn, project, proposal), member, actor, now)
            elif action == "accept_responsibility":
                conn.execute(
                    "UPDATE governance_consents SET accepted_at=? "
                    "WHERE proposal_id=? AND member_id=?",
                    (now, proposal, member),
                )
            conn.execute(
                "UPDATE governance_proposals SET version=version+1 WHERE id=?", (proposal,)
            )
            _remember(conn, project, actor, key, digest, proposal)
            self._finish(repo, row, now)
            return _view(conn, _proposal(conn, project, proposal), member, actor, now)

    def finish_due(self) -> None:
        now = int(self.clock())
        with self.database.transaction() as repo:
            conn = repo.connection
            if not installed(conn):
                return
            due = conn.execute(
                """SELECT p.project_id,p.id FROM governance_proposals p
                   WHERE p.status='pending' AND p.deadline<=?
                     AND (
                         NOT EXISTS (SELECT 1 FROM governance_consents c
                                     WHERE c.proposal_id=p.id AND c.accepted_at IS NULL)
                         OR (SELECT count(*) FROM governance_ballots b
                             WHERE b.proposal_id=p.id AND b.vote='yes')
                             <= (SELECT count(*) FROM governance_ballots b
                                 WHERE b.proposal_id=p.id) / 2
                     )
                   ORDER BY p.deadline,p.id LIMIT 32""",
                (now,),
            ).fetchall()
        if due:
            with self.database.transaction(write=True) as repo:
                conn = repo.connection
                for project, proposal in due:
                    row = _one(
                        conn,
                        "SELECT * FROM governance_proposals WHERE project_id=? AND id=?",
                        (project, proposal),
                    )
                    if row is not None and row["status"] == "pending":
                        self._finish(repo, row, now)

    def _finish(self, repo, row, now):
        conn = repo.connection
        counts, total, voted = _counts(conn, row["id"])
        if row["collective"] and now < row["deadline"] and voted < total:
            return
        won = not row["collective"] or (
            voted >= (2 * total + 2) // 3 and counts.get("yes", 0) >= total // 2 + 1
        )
        result, error = None, None
        if not _still_current(conn, row, now):
            status = "stale"
        elif not won:
            status = "rejected"
        elif conn.execute(
            "SELECT 1 FROM governance_consents WHERE proposal_id=? AND accepted_at IS NULL",
            (row["id"],),
        ).fetchone():
            return
        else:
            conn.execute("SAVEPOINT apply_governance_decision")
            try:
                result = self._apply(repo, row, now)
            except DomainError as exc:
                conn.execute("ROLLBACK TO apply_governance_decision")
                status, error = "blocked", exc.code
            else:
                status = "accepted"
            finally:
                conn.execute("RELEASE apply_governance_decision")
        conn.execute(
            """UPDATE governance_proposals SET status=?,version=version+1,result_ref=?,error_code=?
               WHERE id=? AND status='pending'""",
            (status, result, error, row["id"]),
        )
        if row["kind"] in outcome_events.COMMANDS and status == "accepted":
            from backend.services import sync_publish

            sync_publish.publish(
                conn,
                row["project_id"],
                "team",
                "project_changed",
                None,
                None,
                None,
                str(uuid4()),
                sync_publish.stamp(),
            )
        if row["kind"] == "defense_format" and status == "accepted":
            from backend.services import defense_format

            defense_format.changed(conn, row["project_id"], now, shared=True)
        if row["kind"] in {
            "replan",
            "responsibility",
            "mode",
            "revoke_delegation",
            "finalize_project",
            "archive_project",
        }:
            from backend.services import work_support

            work_support.refresh(conn, row["project_id"], now)
        if row["kind"] != "appoint_reviewer":
            record_event(
                conn,
                row["project_id"],
                row["author_id"],
                "governance_decision_changed",
                status=status,
            )

    def _apply(self, repo: Repository, row: Row, now: int) -> str | None:
        conn = repo.connection
        project, actor, kind = (row[key] for key in ("project_id", "author_id", "kind"))
        key = f"governance:{row['id']}"
        payload = json.loads(row["payload"])
        state = policy.read(conn, project, now)
        if (kind, payload.get("field")) in PHASES:
            field = payload.pop("field")
            if field == "roster":
                result = self.lobby.confirm(
                    project, actor, ConfirmTeam.model_validate(payload), governance_repo=repo
                )
                return result["confirmation"]["id"]
            if field == "verification":
                from backend.services.verification import decide_requirement

                target = payload.pop("requirement_id")
                body = RequirementDecisionWrite.model_validate(payload)
                member, _, _ = policy.identity(conn, project, actor)
                return decide_requirement(conn, project, actor, member, target, body, payload, key)[
                    "id"
                ]
            if field == "milestone":
                point = payload.pop("milestone_id")
                body = MilestoneWrite.model_validate(payload)
                return self.milestones.confirm(
                    project, actor, point, body, key, None, governance_repo=repo
                )["id"]
            if field == "restore":
                from backend.services import epilogue

                if state.leader or not row["collective"] or not project_archived(conn, project):
                    raise DomainError("restore_unavailable", "Условия восстановления изменились.")
                return epilogue.restore(
                    conn, project, actor, payload["expected_archive_version"], collective=True
                )["outcome_id"]
        if kind == "practice_window":
            from backend.services import practice

            return practice.apply_vote(conn, project, row["id"], now)
        if kind == "mode":
            return self._change_mode(conn, project, actor, state, payload, now)
        if kind == "ownership":
            recipient = _member(conn, project, payload["recipient_id"], {"member", "teamlead"})
            if is_guest(conn, recipient[0]):
                raise DomainError("registered_account_required", "Владельцу нужен аккаунт.", 403)
            _state_change(conn, project, state, state.mode, owner=recipient[0])
            return payload["recipient_id"]
        if kind == "delegate":
            self._validate_grant(conn, project, payload, now, now)
            recipient = payload["recipient_id"]
            _, _, epoch = _member(conn, project, recipient, {"mentor"})
            grant = str(uuid4())
            expires = int(GovernanceGrant.model_validate(payload).expires_at.timestamp())
            conn.execute(
                """INSERT INTO governance_delegations
                   (id,project_id,proposal_id,recipient_id,membership_epoch,scope,actions,reason,expires_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    grant,
                    project,
                    row["id"],
                    recipient,
                    epoch,
                    payload["scope"],
                    encode(sorted(payload["actions"])),
                    payload["reason"],
                    expires,
                ),
            )
            return grant
        if kind == "revoke_delegation":
            grant = _grant(conn, project, payload["delegation_id"])
            self._revoke(conn, project, grant, state, now)
            return grant["id"]
        if kind == "merge_problem":
            from backend.services import problem_merges

            return problem_merges.apply(conn, project, payload, row["id"], now)
        if kind == "archive_project":
            from backend.services import epilogue

            return epilogue.archive(
                conn, project, actor, now, payload["expected_archive_version"], row["id"]
            )
        if kind == "finalize_project":
            from backend.services import epilogue

            return epilogue.finish(
                conn, project, actor, now, ProjectOutcomeWrite.model_validate(payload), row["id"]
            )
        if kind in outcome_events.EVENTS:
            return row["id"]
        if kind == "defense_format":
            # The accepted proposal is the versioned record. _still_current rechecks consent.
            return row["id"]
        if kind == "submit_project":
            from backend.services.defense import submit

            return submit(conn, project, actor, key, DefenseSubmission.model_validate(payload))
        if kind in {"external_transfer", "external_dialogue_transfer"}:
            from backend.services.external_processing import set_project_permissions

            return str(
                set_project_permissions(
                    conn,
                    project,
                    actor,
                    (
                        ExternalOperationChoice if "operation" in payload else ExternalProjectChoice
                    ).model_validate(payload),
                    now,
                    dialogue=kind == "external_dialogue_transfer",
                )
            )
        if kind == "requirements":
            item = self.cases.approve(
                project,
                actor,
                key,
                ApproveRequirements.model_validate(payload),
                governance_repo=repo,
            )
            return item["id"]
        if kind in {"concept", "roles", "roles_reconfirm", "passport"}:
            if kind == "roles_reconfirm":
                return self.launch.reconfirm(
                    project, actor, key, Decision.model_validate(payload), governance_repo=repo
                )["id"]
            concept = payload.pop("concept_id", None)
            choice = ConceptDecision if concept else Decision
            item = self.launch.decide(
                project,
                "concepts" if concept else kind,
                actor,
                key,
                choice.model_validate(payload),
                concept,
                governance_repo=repo,
            )
            return item["id"]
        if kind == "plan":
            item = self.planning.approve(
                project, actor, key, ApprovePlan.model_validate(payload), governance_repo=repo
            )
            return item["id"]
        if kind == "architecture":
            resource = payload.pop("resource_id")
            return self.technical.mutate(
                project,
                actor,
                key,
                None,
                TechnicalApproval.model_validate(payload),
                resource,
                governance_repo=repo,
            )["id"]
        if kind == "replan" and payload.get("field") == "route":
            from backend.services import replanning

            return replanning.apply(
                repo, project, actor, payload, row["id"], self.planning.clock(), now
            )
        if kind == "replan" and payload.get("field") == "calendar":
            result = self.planning.reschedule(repo, project, actor, payload)
            from backend.services import replanning

            replanning.record_existing(conn, project, row["id"], now)
            return result
        if kind == "responsibility" and payload.get("field") == "reviewer":
            return self.planning.change_reviewer(repo, project, actor, payload)
        if kind in {"responsibility", "replan"}:
            result = self.planning.reassign(repo, project, actor, payload, row["id"])
            from backend.services import replanning

            replanning.record_existing(conn, project, row["id"], now)
            return result
        if kind == "appoint_reviewer":
            from backend.services.discussion_disputes import appoint_collectively

            appoint_collectively(
                conn,
                project,
                payload["dispute_id"],
                payload["recipient_id"],
                payload["expected_version"],
                actor,
                now,
            )
            return payload["dispute_id"]
        raise ValueError(f"Unknown decision {kind}")

    @staticmethod
    def _change_mode(conn, project, actor, state, payload, now):
        from backend.services.memberships import change_lead

        mode, leader = payload["mode"], payload["leader_id"]
        if mode == "teamlead" and not (leader or state.leader):
            raise DomainError(
                "teamlead_required", "Укажите нового тимлида и получите его согласие."
            )
        if mode == "solo" and (
            not state.leader
            or len(policy.participants(conn, project)) != 1
            or _member(conn, project, state.leader, {"teamlead"})[0] != state.owner
        ):
            raise DomainError("solo_unavailable", "Нужен единственный участник-владелец.")
        if leader and mode != "teamlead":
            raise DomainError(
                "invalid_mode_recipient", "Назначение доступно в режиме тимлида.", 422
            )
        if leader and leader != state.leader:
            change_lead(conn, project, actor, state.leader, leader)
        conn.execute(
            """UPDATE governance_delegations SET revoked_at=?,version=version+1
               WHERE project_id=? AND scope='coordinator' AND revoked_at IS NULL""",
            (now, project),
        )
        _state_change(conn, project, state, mode)
        return mode

    @staticmethod
    def _revoke(conn, project, grant, state, now):
        if grant["revoked_at"] is not None:
            return
        conn.execute(
            "UPDATE governance_delegations SET revoked_at=?,version=version+1 WHERE id=?",
            (now, grant["id"]),
        )
        if grant["scope"] == "team_mentor":
            from backend.services import mentor_overview, mentor_questions

            mentor_overview.refresh(conn, project)
            mentor_questions.refresh(conn, project, now)
        if grant["recipient_id"] == state.coordinator and grant["scope"] == "coordinator":
            _state_change(conn, project, state, "collective")

    def delegations(self, project, actor, token, limit, offset):
        with self.database.transaction() as repo:
            conn = repo.connection
            member, role, _ = self._session(conn, project, actor, token)
            rows = conn.execute(
                """SELECT d.id FROM governance_delegations d
                   JOIN governance_proposals p ON p.id=d.proposal_id WHERE d.project_id=? AND
                   (p.author_id=? OR d.recipient_id=? OR ?)
                   ORDER BY d.rowid DESC LIMIT ? OFFSET ?""",
                (project, actor, member, role == "teamlead", limit, offset),
            ).fetchall()
            now = int(self.clock())
            return [
                _grant_view(conn, _grant(conn, project, r[0]), member, actor, now) for r in rows
            ]

    def delegation(self, project, actor, token, key, identifier, expected, action):
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            member, _, _ = self._session(conn, project, actor, token)
            now = int(self.clock())
            row = _grant(conn, project, identifier)
            view = _grant_view(conn, row, member, actor, now)
            digest, earlier = _key(conn, project, actor, key, [identifier, expected, action])
            if earlier:
                return view
            if row["version"] != expected:
                raise DomainError("version_conflict", "Полномочие изменилось.")
            if action not in view["allowed_actions"]:
                raise DomainError("governance_action_unavailable", "Действие недоступно.", 403)
            state = policy.read(conn, project, now)
            if action == "accept":
                proposal = _proposal(conn, project, row["proposal_id"])
                if not _still_current(conn, proposal, now):
                    raise DomainError("version_conflict", "Основания делегирования изменились.")
                if row["scope"] == "coordinator":
                    conn.execute(
                        """UPDATE governance_delegations SET revoked_at=?,version=version+1
                           WHERE project_id=? AND scope='coordinator' AND id<>?
                             AND revoked_at IS NULL""",
                        (now, project, identifier),
                    )
                    _state_change(conn, project, state, "delegated")
                conn.execute(
                    "UPDATE governance_delegations SET accepted_at=?,version=version+1 WHERE id=?",
                    (now, identifier),
                )
                if row["scope"] == "team_mentor":
                    from backend.services import mentor_overview

                    mentor_overview.refresh(conn, project)
            else:
                self._revoke(conn, project, row, state, now)
            _remember(conn, project, actor, key, digest, identifier)
            from backend.services import work_support

            work_support.refresh(conn, project, now)
            return _grant_view(conn, _grant(conn, project, identifier), member, actor, now)
