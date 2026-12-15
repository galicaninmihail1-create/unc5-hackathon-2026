"""Minimize a live job's existing context for an explicit, job-specific choice.

This module never sends anything. Project authority covers only the working
material. Closed messages, quotations and declared profiles have separate owners.
"""

import json
from dataclasses import dataclass, field
from sqlite3 import Row
from time import time

from backend.ai.case_analysis import MAX_CONTEXT
from backend.ai.hako_context import select_fields
from backend.database.hako import authority_version
from backend.database.launch import SKILL_FIELDS
from backend.database.store import encode
from backend.services import external_processing as grants
from backend.services import governance_policy
from backend.services.auth import unauthenticated, user_for_session
from backend.services.errors import DomainError, not_found


def unavailable():
    return DomainError("external_source_unavailable", "Для обработки нужен проверенный источник.")


def _digest(value):
    return grants._digest(encode(value))


def roster(conn, project):
    return {
        member: (person, role, epoch)
        for member, person, role, epoch in conn.execute(
            """SELECT m.id,m.user_id,m.role,coalesce(e.version,0)
               FROM project_memberships m LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE m.project_id=? AND m.state='active' ORDER BY m.id""",
            (project,),
        )
    }


@dataclass(frozen=True)
class Projection:
    text: str = field(repr=False)
    validation: dict = field(repr=False)
    version: str
    category: str
    audience: str
    sections: list[str]
    owners: dict[str, dict] = field(repr=False)


class Sources:
    def __init__(self, conn, row):
        self.conn = conn
        self.project = row["project_id"]
        self.people = roster(conn, self.project)
        self.members = {v[0]: k for k, v in self.people.items()}
        self.actor = self.members.get(row["actor_id"])
        self.refs = []
        self.owners = {}
        self.personal = False
        self.require(self.actor)

    def require(self, member):
        if not member or member not in self.people:
            raise unavailable()
        return self.owners.setdefault(member, {})

    def original(self, table, identifier):
        # The table names come only from the fixed selections below.
        author = self.conn.execute(
            f"SELECT author_id FROM {table} WHERE project_id=? AND id=?",
            (self.project, identifier),
        ).fetchone()
        if not author:
            raise unavailable()
        member = self.members.get(author[0])
        self.require(member).setdefault("project_sources", []).append(identifier)
        self.refs.append([table, identifier, member])
        return member

    def launch(self, operation, versions, context):
        data = select_fields(
            context,
            (
                "project_id",
                "operation",
                "versions",
                "requirements",
                "event",
                "preliminary_roles",
                "selected_concept",
                "earliest_work_at",
                "mentor_reviewer_ids",
                "project_kind",
                "passport",
            ),
        )
        self.original("case_versions", versions["case_version_id"])
        self.original("requirement_revisions", versions["requirements_id"])
        for key in ("preliminary_roles_id", "selection_id", "refined_roles_id", "passport_id"):
            if ref := versions.get(key):
                self.original("launch_versions", ref)
        if operation == "plan_generation":
            fields = ("availability",)
        elif operation == "concept_generation":
            fields = ()  # Roles are already selected. Do not send questionnaires.
        else:
            fields = (*SKILL_FIELDS, "technical_level", "preferred_directions")
        people = {}
        for member, profile in context["participants"].items():
            selected = select_fields(profile, fields)
            people[member] = selected
            self.require(member)["profile"] = selected
            self.personal |= bool(selected)
        for mentor in context.get("mentor_reviewer_ids", []):
            self.require(mentor)["reviewer"] = mentor
        data["participants"] = people
        return data

    def review(self, versions, context):
        result = versions["result_id"]
        member = self.original("task_result_revisions", result)
        self.require(member)["report"] = select_fields(
            context, ("summary", "reported_checks", "limitations")
        )
        self.original("case_versions", versions["case_version_id"])
        for material in context["materials"]:
            owner = self.original("task_result_evidence", material["id"])
            if fragment := material.get("text_excerpt"):
                self.require(owner).setdefault("fragments", []).append(fragment)
        return select_fields(
            context,
            (
                "project_id",
                "task_id",
                "result_id",
                "result_version",
                "criteria",
                "requirements",
                "materials",
                "summary",
                "reported_checks",
                "limitations",
                "dependencies",
            ),
        )

    def message(self, versions, identifier, group):
        thread = versions["thread_id"]
        if group:
            item = self.conn.execute(
                """SELECT author_id,body,reply_to FROM discussion_messages
                   WHERE project_id=? AND discussion_id=? AND id=? AND is_hako=0""",
                (self.project, thread, identifier),
            ).fetchone()
            if (
                item
                and not self.conn.execute(
                    """SELECT 1 FROM discussion_periods WHERE discussion_id=? AND member_id=?
                   AND id IN (SELECT value FROM json_each(?)) AND ceiling IS NULL""",
                    (thread, item[0], encode(group["period_ids"])),
                ).fetchone()
            ):
                raise unavailable()
        else:
            item = self.conn.execute(
                """SELECT author_id,body,reply_to FROM chat_messages
                   WHERE project_id=? AND thread_id=? AND id=? AND author_kind='participant'""",
                (self.project, thread, identifier),
            ).fetchone()
        if not item:
            raise unavailable()
        owner, body, parent = item
        self.require(owner).setdefault("messages", []).append({"id": identifier, "text": body})
        self.refs.append([thread, identifier, owner, _digest(body)])
        return owner, body, parent

    def dialogue(self, versions, context):
        group = versions.get("group_basis")
        team = versions.get("team_basis")
        private = not (team or group)
        self.personal = private or bool(group)
        owner, message, parent = self.message(versions, versions["source_id"], group)
        if owner != self.actor or message != context["request"]:
            raise unavailable()
        # At most the explicitly replied-to human entry, and only from the same
        # proven window. No prior model answer, system initiative or full history.
        data = select_fields(
            context, ("request", "task", "work_facts", "problem", "help_policy", "decision_basis")
        )
        history = []
        if parent and (group or team) and parent in (group or team)["source_ids"]:
            entry = self.conn.execute(
                "SELECT 1 FROM chat_messages WHERE id=? AND thread_id=? "
                "AND author_kind='participant'",
                (parent, versions["thread_id"]),
            ).fetchone()
            if group or entry:
                _, body, _ = self.message(versions, parent, group)
                history.append({"body": body, "author_kind": "participant"})
        data.update(
            history=history,
            history_truncated=bool(
                context["history_truncated"] or len(context["history"]) > len(history)
            ),
        )
        if private:
            own = self.require(self.actor)
            for key in ("memory", "declared_profile", "tool_availability"):
                if key in context:
                    own[key] = data[key] = context[key]
            if "competence" in context:
                own["competence"] = data["competence"] = select_fields(
                    context["competence"], ("direction", "assistance")
                )
            if "task_diagnosis" in context:
                data["task_diagnosis"] = select_fields(
                    context["task_diagnosis"],
                    ("work_state", "urgency", "active_blockers", "help_strategy"),
                )
        if "summary" in context:
            if not group:
                raise unavailable()
            quotes = context["summary"]["authorized_excerpts"]
            for grant, fragment in zip(versions["guide"]["excerpt_ids"], quotes, strict=True):
                source = self.conn.execute(
                    """SELECT author_id,source_id,source_digest,version,start_offset,end_offset
                       FROM discussion_excerpt_grants WHERE id=? AND project_id=?
                       AND discussion_id=?
                       AND purpose='summary' AND revoked_at IS NULL""",
                    (grant, self.project, versions["thread_id"]),
                ).fetchone()
                if not source:
                    raise unavailable()
                self.refs.append([grant, *source])
                self.require(source[0]).setdefault("excerpts", []).append(
                    {"excerpt_id": grant, "text": fragment}
                )
            data["summary"] = context["summary"]
        if "defense_question" in context:
            # Exclude earlier private feedback and all unrelated results.
            data["defense_question"] = select_fields(
                context["defense_question"],
                (
                    "question",
                    "concept",
                    "constraints",
                    "requirement",
                    "task",
                    "confirmed_readiness",
                    "turn",
                    "clarification",
                    "jury_prediction",
                ),
            )
        if "work_package" in context:
            data["work_package"] = select_fields(
                context["work_package"],
                (
                    "purpose",
                    "target",
                    "task",
                    "requirements",
                    "acceptance_criteria",
                    "instructions",
                    "report_fields",
                ),
            )
        return data


def build(conn, row, as_of):
    from backend.services.hako_jobs import JobService

    operation = row["operation"]
    versions = json.loads(row["input"])
    if operation not in grants.PURPOSES or "mentor_overview" in versions:
        raise unavailable()
    # Do not accept client-composed payloads or persisted prompt copies.
    raw, validation = JobService._project_context(conn, row, as_of)
    context = json.loads(raw)
    sources = Sources(conn, row)
    if operation == "conversation":
        body = sources.dialogue(versions, context)
        content = validation = body
        audience = (
            versions.get("group_basis")
            or versions.get("team_basis")
            or [sources.actor, versions["epoch"]]
        )
    else:
        if operation == "result_review":
            body = sources.review(versions, context["untrusted_project"])
        else:
            body = sources.launch(operation, versions, context["untrusted_project"])
            if operation in ("role_suggestion", "role_refinement"):
                validation = {**validation, "people": body["participants"]}
        content = {"untrusted_project": body}
        audience = sources.people
    grants.check_projection(content)
    text = encode(content)
    if len(text) > MAX_CONTEXT:
        raise unavailable()
    # The only time-dependent field is a server-generated scheduling bound.
    # It is checked against as_of at dispatch and is part of the final byte digest.
    static = {k: v for k, v in body.items() if k != "earliest_work_at"}
    audience_hash = _digest(
        [
            audience,
            grants.audience_revision(conn, row["project_id"], versions),
            {m: sources.people[m] for m in sorted(sources.owners)},
        ]
    )
    basis = [
        grants._purpose_proof(conn, row["project_id"], operation, now=int(time())),
        row["id"],
        row["project_id"],
        row["actor_id"],
        authority_version(conn, row["project_id"]),
        versions,
        sources.refs,
        static,
        audience_hash,
    ]
    return Projection(
        text,
        validation,
        _digest(basis),
        "personal" if sources.personal else "ordinary_project",
        audience_hash,
        sorted(body),
        sources.owners,
    )


def _valid(row, data):
    return grants._live(row) and row[5] and json.loads(row[6]) == data


def _basis(conn, row, projection, member, now):
    project, operation = row["project_id"], row["operation"]
    user = conn.execute(
        "SELECT user_id FROM project_memberships WHERE project_id=? AND id=? AND state='active'",
        (project, member),
    ).fetchone()
    if not user or member not in projection.owners:
        raise not_found("Источник")
    person = user[0]
    refs = []
    missing = False
    for scope, subject, expected in (
        ("operation_project", operation, grants._purpose_proof(conn, project, operation, now=now)),
        (
            "operation_personal",
            f"{operation}:{person}",
            grants._purpose_proof(conn, project, operation),
        ),
    ):
        consent = grants._consent(conn, project, scope, subject)
        if not _valid(consent, expected):
            missing = True
        refs.append((scope, subject, consent[4] if consent else 0))
    initiator = 0
    if person != row["actor_id"]:
        # Another contributor must not even learn of an unoffered private job.
        origin, _, _ = governance_policy.identity(conn, project, row["actor_id"])
        author, _, version, _ = _grant(conn, row, projection, origin, now)
        if not author:
            raise not_found("Источник")
        initiator = version
    signature = _digest([projection.version, member, refs, initiator])
    return signature, refs, missing


def _grant(conn, row, projection, member, now):
    subject = f"{row['id']}:{member}"
    choice = grants._consent(conn, row["project_id"], "projection_source", subject)
    if not choice or not grants._live(choice) or not choice[5] or choice[1] != member:
        return False, [], 0, None
    basis = json.loads(choice[6])
    if (
        not isinstance(basis, list)
        or len(basis) != 3
        or type(basis[2]) is not int
        or basis[2] <= now
    ):
        return False, [], 0, None
    signature, refs, missing = _basis(conn, row, projection, member, now)
    if missing or basis[:2] != [row["operation"], signature]:
        return False, [], 0, None
    return True, [*refs, ("projection_source", subject, choice[4])], choice[4], basis[2]


def attest(conn, row, projection, now):
    refs, until = set(), []
    for owner in projection.owners:
        valid, grants_used, _, expires = _grant(conn, row, projection, owner, now)
        if not valid:
            return None
        refs.update(grants_used)
        until.append(expires)
    versions = json.loads(row["input"])
    refs = tuple(sorted(refs))
    return grants.TransferEvidence(
        row["project_id"],
        row["actor_id"],
        row["case_version_id"],
        "gigachat",
        projection.category,
        grants.CURRENT_POLICY,
        grants._digest(projection.text),
        tuple(ref[2] for ref in refs),
        operation=row["operation"],
        message_id=versions.get("source_id"),
        audience_digest=projection.audience,
        consent_refs=refs,
        valid_until=min(until),
        policy_digest=projection.version,
    )


def _projection_view(
    operation, view, job_id, *, signature=None, projection=None, member=None, until=None
):
    return {
        **grants.purpose_view(operation, view),
        "job_id": job_id,
        "projection_version": signature,
        "category": projection.category if projection else None,
        "expires_at": until,
        "sections": projection.sections if projection else [],
        "own_material": projection.owners[member] if projection else {},
    }


def choice(conn, jobs, project, actor, token, job_id, *, body=None, key=None):
    from backend.services.hako_jobs import fresh

    conn.row_factory = Row
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    identity = governance_policy.identity(conn, project, actor)
    member = identity[0]
    subject = f"{job_id}:{member}"
    scope = "projection_source"
    current = grants._consent(conn, project, scope, subject)
    row = jobs._get(conn, job_id, project)
    if current and current[0] != actor:
        raise not_found("Источник")
    if body is not None and not body.allow and current:
        # Even if the source, authority or another contributor has gone away,
        # the signer may revoke without retrieving any source material.
        operation = json.loads(current[6])[0]
        view = grants._change_scope(
            conn, project, scope, subject, actor, identity, key, body, [operation], None
        )
        return _projection_view(operation, view, job_id)
    if not row or row["operation"] not in grants.PURPOSES:
        raise not_found("Источник")
    operation = row["operation"]
    if operation == "conversation":
        from backend.services import discussions

        versions = json.loads(row["input"])
        if "mentor_overview" in versions:
            raise not_found("Источник")
        basis = versions.get("group_basis")
        if basis is not None:
            period = discussions._periods(conn, project, versions["thread_id"]).get(member)
            if not period or period["id"] not in basis.get("period_ids", []):
                raise not_found("Источник")
    now = int(time())
    try:
        if row["state"] not in ("queued", "running") or not fresh(conn, row, jobs.settings):
            raise unavailable()
        if row["state"] == "running" and row["lease_until"] <= jobs.clock():
            raise unavailable()
        if row["actor_id"] != actor:
            initiator, _, _ = governance_policy.identity(conn, project, row["actor_id"])
            offered = grants._consent(conn, project, scope, f"{job_id}:{initiator}")
            if not (grants._live(offered) and offered[5]):
                raise not_found("Источник")
        projection = build(conn, row, jobs.planning_clock())
        signature, _, missing = _basis(conn, row, projection, member, now)
    except DomainError:
        if current and body is None and current[2] == identity[2]:
            view = grants._view(scope, None, current, [operation])
            return _projection_view(operation, view, job_id)
        if row["actor_id"] != actor:
            raise not_found("Источник") from None
        raise
    until = None
    if current and current[5]:
        stored = json.loads(current[6])
        if len(stored) == 3:
            until = stored[2]
    if body is not None:
        if body.allow:
            until = int(body.expires_at.timestamp())
            if body.projection_version != signature or missing or until <= now:
                raise unavailable()
        else:
            until = None
        proof = [operation, signature, until] if body.allow else [operation]
        view = grants._change_scope(
            conn, project, scope, subject, actor, identity, key, body, proof, None
        )
        current = grants._consent(conn, project, scope, subject)
        until = json.loads(current[6])[2] if current[5] else None
    proof = [operation, signature, until] if current and current[5] else [operation]
    view = grants._view(scope, None, current, proof)
    if view["status"] == "allowed" and (missing or not until or until <= now):
        view["status"] = "stale"
    return _projection_view(
        operation,
        view,
        job_id,
        signature=signature,
        projection=projection,
        member=member,
        until=until,
    )


def pending(conn, jobs, project, actor, token, limit, offset):
    if user_for_session(conn, token).id != actor:
        raise unauthenticated()
    governance_policy.identity(conn, project, actor)
    rows = conn.execute(
        """SELECT j.id FROM ai_jobs j WHERE j.project_id=? AND j.operation<>'case_analysis'
           AND j.state IN ('queued','running') AND (j.actor_id=? OR EXISTS (
             SELECT 1 FROM external_processing_consents c WHERE c.project_id=j.project_id
               AND c.scope='projection_source' AND c.subject_id=j.id || ':' || c.membership_id
               AND c.actor_id=j.actor_id AND c.allowed=1))
           ORDER BY j.created_at DESC,j.rowid DESC""",
        (project, actor),
    )
    page = []
    for (job,) in rows:
        try:
            item = choice(conn, jobs, project, actor, token, job)
        except DomainError as exc:
            if exc.status == 401:
                raise
            continue
        if not item["projection_version"]:
            continue
        if offset:
            offset -= 1
        else:
            page.append(item)
        if len(page) == limit:
            break
    return page
