"""Internal discussion commands. Callers use the existing SQLite write transaction."""

import hashlib
from datetime import UTC, datetime
from sqlite3 import Connection, Row
from uuid import uuid4

from backend.config import discussion_ttl_seconds
from backend.database.execution import identity_table
from backend.database.store import encode
from backend.services import discussion_basis, governance_policy, sync_feed, sync_publish
from backend.services.errors import DomainError, not_found

DEFAULT_TTL_SECONDS = 24 * 60 * 60
DECISIONS = {"accept", "refuse", "defer", "withdraw"}


def _actor(conn: Connection, project: str, actor: str) -> tuple[str, str, int]:
    conn.row_factory = Row
    membership = sync_feed.scope_for(conn, project, actor)
    if membership[1] not in {"member", "teamlead"}:
        raise not_found("Обсуждение")
    return membership


def _team(conn: Connection, project: str) -> dict[str, int]:
    return dict(
        conn.execute(
            """SELECT m.id,coalesce(e.version,0) FROM project_memberships m
               LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE m.project_id=? AND m.state='active' AND m.role IN ('member','teamlead')""",
            (project,),
        )
    )


def _server_proposals_installed(conn: Connection) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 36


def _server_proposal(conn: Connection, proposal: Row) -> bool:
    return _server_proposals_installed(conn) and bool(proposal["is_hako"])


def _problem_recipients(conn: Connection, project: str, issue: str, now: int) -> set[str]:
    additional = ""
    assistance = conn.execute("PRAGMA user_version").fetchone()[0] >= 37
    if assistance:
        additional = """ OR json_extract(t.data,'$.priority')='high'
            OR json_extract(t.data,'$.integration')=1 OR EXISTS (
                SELECT 1 FROM work_support s
                WHERE s.blocker_id=b.id AND s.closed_at IS NULL AND s.circumstance<>'blocker'
            )"""
    targets = {
        row[0]
        for row in conn.execute(
            f"""WITH blocker AS (
                   SELECT b.task_id,b.related_task_id,b.plan_id FROM task_blockers b
                   JOIN tasks t ON t.id=b.task_id
                   JOIN plan_versions p ON p.id=b.plan_id
                   WHERE b.project_id=? AND b.id=? AND b.resolved_at IS NULL
                     AND p.state='approved'
                     AND (json_extract(t.data,'$.priority')='critical' {additional})
                     AND json_extract(t.data,'$.status') IN ('todo','in_progress')
               ), affected AS (
                   SELECT task_id FROM blocker UNION SELECT related_task_id FROM blocker
                   UNION SELECT d.prerequisite_id FROM task_dependencies d JOIN blocker b
                       ON d.task_id=b.task_id AND d.plan_id=b.plan_id
                   UNION SELECT d.task_id FROM task_dependencies d JOIN blocker b
                       ON d.prerequisite_id=b.task_id AND d.plan_id=b.plan_id
               ), targets AS (
                   SELECT a.membership_id FROM task_assignments a JOIN affected t
                       ON t.task_id=a.task_id WHERE a.ended=0
                   UNION SELECT c.membership_id FROM task_collaborators c JOIN affected t
                       ON t.task_id=c.task_id WHERE c.ended_at IS NULL
                   UNION SELECT id FROM project_memberships
                       WHERE project_id=? AND role='teamlead' AND EXISTS (SELECT 1 FROM blocker)
               )
               SELECT m.id FROM targets JOIN project_memberships m ON m.id=targets.membership_id
               WHERE m.project_id=? AND m.state='active' AND m.role IN ('member','teamlead')""",
            (project, issue, project, project),
        )
    }
    if assistance and targets:
        from backend.services.work_support import discussion_specialist

        if specialist := discussion_specialist(conn, project, issue, now):
            targets.add(specialist)
    return targets


def propose_critical_blocker(conn: Connection, project: str, actor: str, issue: str, now: int):
    if not _server_proposals_installed(conn):
        return
    targets = _problem_recipients(conn, project, issue, now)
    member, _, epoch = _actor(conn, project, actor)
    if member not in targets or not 2 <= len(targets) <= 51:
        return
    room = conn.execute(
        "SELECT state FROM discussions WHERE project_id=? AND issue_id=?", (project, issue)
    ).fetchone()
    if room and room["state"] == "active":
        return
    prior = conn.execute(
        """SELECT * FROM discussion_proposals WHERE project_id=? AND issue_id=?
           AND is_hako=1 ORDER BY rowid DESC LIMIT 1""",
        (project, issue),
    ).fetchone()
    # Only a new work basis or a changed audience warrants a fresh human ballot.
    # Neither a timeout nor closing the room by itself warrants another invitation.
    if prior:
        previous = dict(
            conn.execute(
                "SELECT member_id,membership_epoch FROM discussion_ballots WHERE proposal_id=?",
                (prior["id"],),
            )
        )
        team = _team(conn, project)
        if previous == {target: team[target] for target in targets} and discussion_basis.current(
            conn, prior
        ):
            return
        conn.execute(
            "UPDATE discussion_proposals SET state='stale' WHERE id=? AND state='pending'",
            (prior["id"],),
        )
    scope = [
        issue,
        prior["id"] if prior else None,
        sorted(targets),
        bool(room),
        member,
        epoch,
    ]
    key = "server:" + hashlib.sha256(encode(scope).encode()).hexdigest()
    propose(conn, project, actor, issue, targets, key, now=now, server=True, reopen=bool(room))


def _working_problem(conn: Connection, project: str, issue: str) -> Row | None:
    identity = identity_table(conn, project)
    return conn.execute(
        f"""SELECT b.id,b.task_id,b.kind,b.description,i.canonical_id
           FROM task_blockers b JOIN plan_versions p
           ON p.id=b.plan_id AND p.project_id=b.project_id JOIN {identity} i ON i.id=b.id
           WHERE b.id=? AND b.project_id=? AND p.state='approved' AND EXISTS (
               SELECT 1 FROM {identity} source JOIN task_blockers report ON report.id=source.id
               WHERE source.project_id=b.project_id AND source.episode_id=i.episode_id
                 AND report.resolved_at IS NULL
           )""",
        (issue, project),
    ).fetchone()


def _issue(conn: Connection, project: str, issue: str) -> None:
    if _working_problem(conn, project, issue) is None:
        raise not_found("Рабочая проблема")


def _blocked_by_related_discussion(conn: Connection, project: str, issue: str) -> bool:
    """Defer ambiguous reports in the same working scope while a dispute is open."""
    from backend.services.problem_merges import related

    identity = identity_table(conn, project)
    candidates = conn.execute(
        f"""SELECT g.id,g.state,current.canonical_id=prior.canonical_id,old.id
           FROM task_blockers b JOIN task_blockers old
           ON old.project_id=b.project_id AND old.id<>b.id
           JOIN discussions g ON g.project_id=old.project_id AND g.issue_id=old.id
           JOIN {identity} current ON current.id=b.id
           JOIN {identity} prior ON prior.id=old.id
           WHERE b.id=? AND b.project_id=? AND (
               current.canonical_id=prior.canonical_id
               OR old.kind=b.kind)""",
        (issue, project),
    ).fetchall()
    # Reopening an existing room still needs the restorative ballot and the
    # excluded person's own approval in _can_reopen. A fresh chat cannot stand in.
    reopening = conn.execute(
        "SELECT 1 FROM discussions WHERE project_id=? AND issue_id=?", (project, issue)
    ).fetchone()
    return any(
        (same_problem and state in {"active", "restricted"})
        or (
            not (same_problem and reopening)
            and (same_problem or related(conn, project, issue, previous))
            and _held(conn, group)
        )
        for group, state, same_problem, previous in candidates
    )


def _contains_prior_group(conn: Connection, project: str, issue: str) -> bool:
    identity = identity_table(conn, project)
    return (
        conn.execute(
            f"""SELECT 1 FROM {identity} current
            JOIN {identity} prior ON prior.project_id=current.project_id
              AND prior.episode_id=current.episode_id
            JOIN discussions g ON g.project_id=prior.project_id AND g.issue_id=prior.id
            WHERE current.project_id=? AND current.id=? LIMIT 1""",
            (project, issue),
        ).fetchone()
        is not None
    )


def _event(conn: Connection, project: str, recipients, now: int) -> None:
    at = datetime.fromtimestamp(now, UTC).isoformat()
    for member in sorted(set(recipients)):
        sync_publish.publish(
            conn,
            project,
            sync_publish.personal(member),
            "chat_changed",
            None,
            None,
            None,
            str(uuid4()),
            at,
        )


def _periods(conn: Connection, project: str, group: str) -> dict[str, Row]:
    team = _team(conn, project)
    return {
        row["member_id"]: row
        for row in conn.execute(
            """SELECT * FROM discussion_periods
               WHERE project_id=? AND discussion_id=? AND ended_reason IS NULL""",
            (project, group),
        )
        if team.get(row["member_id"]) == row["membership_epoch"]
    }


def _access(conn: Connection, project: str, group: str, member: str) -> tuple[Row, Row]:
    period = _periods(conn, project, group).get(member)
    if period is None:
        raise not_found("Обсуждение")
    row = conn.execute("SELECT * FROM discussions WHERE id=? AND project_id=?", (group, project))
    return row.fetchone(), period


def _command(conn: Connection, project: str, member: str, op: str, key: str, fields) -> tuple:
    digest = hashlib.sha256(encode(fields).encode()).hexdigest()
    prior = conn.execute(
        """SELECT digest,resource_id FROM discussion_commands
           WHERE project_id=? AND member_id=? AND operation=? AND key=?""",
        (project, member, op, key),
    ).fetchone()
    if prior and prior[0] != digest:
        raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
    return digest, prior[1] if prior else None


def _remember(
    conn: Connection, project: str, member: str, op: str, key: str, digest: str, id_: str
):
    conn.execute(
        "INSERT INTO discussion_commands VALUES (?,?,?,?,?,?)",
        (project, member, op, key, digest, id_),
    )


def request_ref(receipt: str) -> str:
    """Correlate a receipt without turning it into an address for a private ballot."""
    return hashlib.sha256(f"discussion-intake:{receipt}".encode()).hexdigest()


def _proposal(conn: Connection, project: str, proposal_id: str, member: str, epoch: int, now: int):
    row = conn.execute(
        """SELECT p.*,b.decision,b.version AS decision_version FROM discussion_proposals p
           JOIN discussion_ballots b ON b.proposal_id=p.id
           WHERE p.project_id=? AND p.id=? AND b.member_id=? AND b.membership_epoch=?
             AND b.invalidated=0""",
        (project, proposal_id, member, epoch),
    ).fetchone()
    if row is None:
        raise not_found("Предложение")
    result = {
        k: row[k]
        for k in ("id", "kind", "state", "version", "expires_at", "decision", "decision_version")
    }
    if result["state"] == "pending" and row["expires_at"] <= now:
        result["state"] = "expired"
    team = _team(conn, project)
    ballots = conn.execute(
        """SELECT member_id,membership_epoch,invalidated FROM discussion_ballots
           WHERE project_id=? AND proposal_id=?""",
        (project, proposal_id),
    ).fetchall()
    audience = {m for m, epoch_, invalid in ballots if not invalid and team.get(m) == epoch_}
    if result["state"] == "pending" and len(audience) != len(ballots):
        result["state"] = "stale"
    server = _server_proposal(conn, row)
    current = not server or audience == _problem_recipients(conn, project, row["issue_id"], now)
    current = current and discussion_basis.current(conn, row)
    if not current and result["state"] == "pending":
        result["state"] = "stale"
    result["origin"] = "hako" if server else "participant"
    group = row["discussion_id"]
    periods = _periods(conn, project, group) if group else {}
    result["discussion_id"] = group if member in periods else None
    if (row["kind"] == "join" and result["state"] == "pending") or (
        row["kind"] in {"create", "reopen"}
        and result["state"] == "accepted"
        and member in periods
        and periods[member]["ceiling"] is None
    ):
        audience.update(m for m, period in periods.items() if period["ceiling"] is None)
    problem = _working_problem(conn, project, row["issue_id"])
    if problem is None and result["state"] == "pending" and row["kind"] in {"create", "reopen"}:
        result["state"] = "stale"
    result["problem"] = dict(problem) if problem is not None else None
    result["proposed_member_ids"] = sorted(audience)
    result["request_ref"] = (
        request_ref(proposal_id)
        if not server and row["kind"] in {"create", "reopen"} and row["author_id"] == member
        else None
    )
    result["allowed_decisions"] = (
        sorted(DECISIONS)
        if current
        and (
            result["state"] == "pending"
            or (
                result["state"] == "accepted"
                and row["kind"] in {"create", "reopen"}
                and result["decision"] != "accept"
                and row["expires_at"] > now
            )
        )
        else []
    )
    return row, result


def _invitees(conn, project, issue, members):
    """Filter the automatic lead invitation under the same canonical restrictions."""
    identity = identity_table(conn, project)
    prior = conn.execute(
        f"""SELECT g.id FROM discussions g JOIN {identity} source ON source.id=g.issue_id
            JOIN {identity} current ON current.canonical_id=source.canonical_id
            WHERE g.project_id=? AND current.id=? LIMIT 1""",
        (project, issue),
    ).fetchone()
    lead = conn.execute(
        """SELECT id FROM project_memberships WHERE project_id=? AND state='active'
           AND role='teamlead'""",
        (project,),
    ).fetchone()
    if prior and any(not _admission_allowed(conn, project, prior[0], target) for target in members):
        return set()
    if lead and (not prior or _admission_allowed(conn, project, prior[0], lead[0])):
        return members | {lead[0]}
    return members


def propose(
    conn: Connection,
    project: str,
    actor: str,
    issue: str,
    invitees: set[str],
    key: str,
    *,
    now: int,
    ttl: int | None = None,
    join_self: bool = False,
    reopen: bool = False,
    server: bool = False,
) -> str:
    """Propose an active problem to human voters. Result is a neutral receipt."""
    member, _, epoch = _actor(conn, project, actor)
    _issue(conn, project, issue)
    if ttl is not None and ttl <= 0:
        raise DomainError("invalid_ttl", "Некорректный срок предложения.", 422)
    team = _team(conn, project)
    if not invitees <= team.keys() or not (invitees - {member}):
        raise DomainError("invalid_recipients", "Выберите участников команды.", 422)
    digest, earlier = _command(
        conn,
        project,
        member,
        "server_propose" if server else "propose",
        key,
        [
            issue,
            sorted(invitees),
            join_self,
            ttl if ttl is not None else DEFAULT_TTL_SECONDS,
            epoch,
            reopen,
        ],
    )
    if earlier:
        return earlier
    conn.execute(
        """UPDATE discussion_proposals SET state='expired' WHERE project_id=? AND scope_key=?
           AND state='pending' AND expires_at<=?""",
        (project, issue, now),
    )
    conn.execute(
        """UPDATE discussion_proposals AS p SET state='stale'
           WHERE project_id=? AND scope_key=? AND state='pending' AND EXISTS (
               SELECT 1 FROM discussion_ballots b
               JOIN project_memberships m ON m.id=b.member_id
               LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
               WHERE b.proposal_id=p.id AND (b.invalidated=1 OR m.state<>'active'
                   OR m.role NOT IN ('member','teamlead')
                   OR b.membership_epoch<>coalesce(e.version,0)))""",
        (project, issue),
    )
    discussion_basis.retire_changed(conn, project, issue)
    # The specialist's permission can expire between scans without a task edit.
    if not server and _server_proposals_installed(conn):
        pending = conn.execute(
            """SELECT id FROM discussion_proposals WHERE project_id=? AND issue_id=?
               AND state='pending' AND is_hako=1 AND kind IN ('create','reopen')""",
            (project, issue),
        ).fetchone()
        if pending:
            previous = {
                r[0]
                for r in conn.execute(
                    "SELECT member_id FROM discussion_ballots WHERE proposal_id=?",
                    (pending[0],),
                )
            }
            if previous != _problem_recipients(conn, project, issue, now):
                conn.execute(
                    "UPDATE discussion_proposals SET state='stale' WHERE id=?", (pending[0],)
                )
    receipt = str(uuid4())
    _remember(
        conn, project, member, "server_propose" if server else "propose", key, digest, receipt
    )
    existing = conn.execute(
        "SELECT * FROM discussions WHERE project_id=? AND issue_id=?", (project, issue)
    ).fetchone()
    kind = "reopen" if reopen else "create"
    joinable_archive = existing is not None and existing["state"] in {"archived", "restricted"}
    if (reopen and not joinable_archive) or (
        not reopen and _contains_prior_group(conn, project, issue)
    ):
        return receipt
    recipients = _invitees(conn, project, issue, invitees | {member})
    if not recipients or (
        existing is not None and not _can_reopen(conn, existing["id"], recipients)
    ):
        return receipt
    if _blocked_by_related_discussion(conn, project, issue):
        return receipt
    identity = identity_table(conn, project)
    if conn.execute(
        f"""SELECT 1 FROM discussion_proposals p JOIN {identity} prior ON prior.id=p.issue_id
            JOIN {identity} current ON current.episode_id=prior.episode_id
            WHERE p.project_id=? AND p.kind=? AND p.state='pending' AND p.expires_at>?
              AND current.id=? LIMIT 1""",
        (project, kind, now, issue),
    ).fetchone():
        return receipt
    if (
        server
        and conn.execute(
            f"""SELECT 1 FROM discussion_proposals p JOIN {identity} prior ON prior.id=p.issue_id
            JOIN {identity} current ON current.episode_id=prior.episode_id
            WHERE p.project_id=? AND p.is_hako=1 AND current.id=?
              AND prior.id<>current.id LIMIT 1""",
            (project, issue),
        ).fetchone()
    ):
        return receipt
    conn.execute(
        """INSERT INTO discussion_proposals
           (id,project_id,issue_id,discussion_id,kind,state,author_id,author_epoch,
            scope_key,roster_version,expires_at)
           VALUES (?,?,?,?,?,'pending',?,?,?,?,?)""",
        (
            receipt,
            project,
            issue,
            existing["id"] if existing else None,
            kind,
            member,
            epoch,
            issue,
            existing["roster_version"] if existing else None,
            now + (discussion_ttl_seconds() if ttl is None else ttl),
        ),
    )
    discussion_basis.remember(conn, project, issue, receipt)
    if server:
        conn.execute("UPDATE discussion_proposals SET is_hako=1 WHERE id=?", (receipt,))
    conn.executemany(
        "INSERT INTO discussion_ballots "
        "(proposal_id,project_id,member_id,membership_epoch,decision,version) VALUES (?,?,?,?,?,?)",
        [
            (
                receipt,
                project,
                target,
                team[target],
                "accept" if target == member and join_self and not server else None,
                int(target == member and join_self and not server),
            )
            for target in recipients
        ],
    )
    _event(conn, project, recipients, now)
    return receipt


def invitation(conn: Connection, project: str, actor: str, proposal_id: str, now: int) -> dict:
    member, _, epoch = _actor(conn, project, actor)
    return _proposal(conn, project, proposal_id, member, epoch, now)[1]


def _admission_allowed(conn: Connection, project: str, group: str, member: str) -> bool:
    # A justified removal releases the group hold and preserves the exclusion.
    # Membership renewals must preserve the exclusion of the same person.
    identity = identity_table(conn, project)
    return (
        conn.execute(
            f"""SELECT 1 FROM discussion_moderation d
           JOIN project_memberships excluded ON excluded.id=d.target_id
           JOIN project_memberships candidate ON candidate.user_id=excluded.user_id
           JOIN discussions active ON active.id=? AND active.project_id=d.project_id
           JOIN discussions origin ON origin.id=d.discussion_id
           JOIN {identity} current ON current.id=active.issue_id
           JOIN {identity} prior ON prior.id=origin.issue_id
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           WHERE d.project_id=? AND candidate.id=?
             AND current.canonical_id=prior.canonical_id
             AND candidate.project_id=d.project_id
             AND (r.verdict IS NOT 'unjustified' OR (NOT EXISTS (
                 SELECT 1 FROM discussion_dispute_settlements s WHERE s.dispute_id=d.id
                 ) AND EXISTS (
                 SELECT 1 FROM discussion_dispute_materials m
                 WHERE m.dispute_id=d.id AND m.kind='decline')))""",
            (group, project, member),
        ).fetchone()
        is None
    )


def _require_admission(conn: Connection, project: str, group: str, members) -> None:
    if any(not _admission_allowed(conn, project, group, member) for member in members):
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")


def _admit(
    conn: Connection, group: str, project: str, members: dict[str, int], floor: int, now: int
) -> None:
    _require_admission(conn, project, group, members)
    conn.executemany(
        """UPDATE discussion_periods SET ended_reason='left'
           WHERE discussion_id=? AND member_id=? AND ended_reason IS NULL
             AND ceiling IS NOT NULL""",
        [(group, member) for member in members],
    )
    conn.executemany(
        """INSERT INTO discussion_periods
           (id,discussion_id,project_id,member_id,membership_epoch,floor) VALUES (?,?,?,?,?,?)""",
        [(str(uuid4()), group, project, member, epoch, floor) for member, epoch in members.items()],
    )
    rooms = encode(_problem_rooms(conn, group))
    conn.executemany(
        """INSERT OR IGNORE INTO discussion_dispute_settlements (dispute_id,settled_at)
           SELECT d.id,? FROM discussion_moderation d
           JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           JOIN project_memberships excluded ON excluded.id=d.target_id
           JOIN project_memberships admitted ON admitted.user_id=excluded.user_id
           WHERE d.discussion_id IN (SELECT value FROM json_each(?))
             AND admitted.project_id=d.project_id AND admitted.id=?
             AND r.verdict='unjustified'""",
        [(now, rooms, member) for member in members],
    )


def decide(
    conn: Connection,
    project: str,
    actor: str,
    proposal_id: str,
    key: str,
    *,
    decision: str,
    expected_version: int,
    expected_decision_version: int,
    now: int,
) -> dict:
    member, _, epoch = _actor(conn, project, actor)
    proposal, view = _proposal(conn, project, proposal_id, member, epoch, now)
    digest, earlier = _command(
        conn,
        project,
        member,
        "decide",
        key,
        [proposal_id, decision, expected_version, expected_decision_version, epoch],
    )
    if earlier:
        return view
    if decision not in DECISIONS:
        raise DomainError("invalid_decision", "Недопустимое решение.", 422)
    if view["state"] == "stale" and proposal["kind"] in {"create", "reopen"}:
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    if view["version"] != expected_version or view["decision_version"] != expected_decision_version:
        raise DomainError("version_conflict", "Предложение или решение изменилось.")
    late_accept = proposal["kind"] in {"create", "reopen"} and view["state"] == "accepted"
    if view["state"] != "pending" and not late_accept:
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    if proposal["expires_at"] <= now:
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    if proposal["kind"] in {"create", "reopen"} and not late_accept:
        _issue(conn, project, proposal["issue_id"])
        issue = proposal["issue_id"]
        if _blocked_by_related_discussion(conn, project, issue) or (
            proposal["kind"] == "create" and _contains_prior_group(conn, project, issue)
        ):
            raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    if late_accept and view["decision"] == "accept":
        raise DomainError("proposal_not_open", "Используйте выход из обсуждения.")
    if not view["allowed_decisions"]:
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    conn.execute(
        """UPDATE discussion_ballots SET decision=?,version=version+1
           WHERE proposal_id=? AND member_id=? AND version=?""",
        (decision, proposal_id, member, expected_decision_version),
    )
    if (
        proposal["kind"] == "close"
        and decision == "refuse"
        and conn.execute("PRAGMA user_version").fetchone()[0] >= 34
    ):
        conn.execute(
            "UPDATE discussion_ballots SET expressed_dissent=1 WHERE proposal_id=? AND member_id=?",
            (proposal_id, member),
        )
    team = _team(conn, project)
    accepted = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT member_id,membership_epoch FROM discussion_ballots "
            "WHERE proposal_id=? AND decision='accept' AND invalidated=0",
            (proposal_id,),
        )
        if team.get(row[0]) == row[1]
    }
    group = proposal["discussion_id"]
    if proposal["kind"] == "create" and group is None and len(accepted) >= 2:
        group = str(uuid4())
        conn.execute(
            "INSERT INTO discussions (id,project_id,issue_id,state) VALUES (?,?,?,'active')",
            (group, project, proposal["issue_id"]),
        )
        _admit(conn, group, project, accepted, 0, now)
        conn.execute(
            "UPDATE discussion_proposals SET state='accepted',discussion_id=? "
            "WHERE id=? AND state='pending'",
            (group, proposal_id),
        )
        _event(conn, project, accepted, now)
    elif group is not None:
        discussion = conn.execute("SELECT * FROM discussions WHERE id=?", (group,)).fetchone()
        periods = _periods(conn, project, group)
        roster = {m for m, period in periods.items() if period["ceiling"] is None}
        version_matches = discussion["roster_version"] == proposal["roster_version"]
        if proposal["kind"] == "close":
            if not version_matches or member not in roster or _held(conn, group):
                raise DomainError("version_conflict", "Состав обсуждения изменился.")
            if roster and set(accepted) == roster:
                _archive(conn, group)
                _advance_roster(conn, group, except_proposal=proposal_id)
                conn.execute(
                    "UPDATE discussion_proposals SET state='accepted' WHERE id=?", (proposal_id,)
                )
                _event(conn, project, roster, now)
        elif proposal["kind"] == "reopen" and not late_accept:
            if not version_matches or discussion["state"] not in {"archived", "restricted"}:
                raise DomainError("version_conflict", "Обсуждение изменилось.")
            eligible = {
                entry[0]
                for entry in conn.execute(
                    "SELECT member_id FROM discussion_ballots WHERE proposal_id=? "
                    "AND invalidated=0",
                    (proposal_id,),
                )
            }
            if not _can_reopen(conn, group, eligible):
                raise DomainError("version_conflict", "Обсуждение изменилось.")
            if len(accepted) >= 2 and _can_reopen(conn, group, accepted.keys()):
                _require_admission(conn, project, group, accepted)
                # A ceiling can only be lifted for the immediately preceding cohort.
                # Otherwise the gap would become visible as part of one continuous interval.
                continuing = {
                    target
                    for target in accepted.keys() & periods.keys()
                    if periods[target]["ceiling"] == discussion["last_sequence"]
                    and archive_version(conn, group, periods[target])
                    == discussion["roster_version"]
                }
                conn.executemany(
                    "UPDATE discussion_periods SET ceiling=NULL WHERE id=?",
                    [(periods[target]["id"],) for target in continuing],
                )
                _admit(
                    conn,
                    group,
                    project,
                    {target: accepted[target] for target in accepted.keys() - continuing},
                    discussion["last_sequence"],
                    now,
                )
                conn.execute("UPDATE discussions SET state='active' WHERE id=?", (group,))
                _advance_roster(conn, group, except_proposal=proposal_id)
                conn.execute(
                    "UPDATE discussion_proposals SET state='accepted' WHERE id=?", (proposal_id,)
                )
                _event(conn, project, accepted, now)
        elif decision == "accept" and member not in roster:
            if discussion["state"] != "active":
                raise DomainError("discussion_read_only", "Обсуждение доступно только для чтения.")
            if proposal["kind"] == "join" and not version_matches:
                raise DomainError("version_conflict", "Состав обсуждения изменился.")
            _admit(conn, group, project, {member: epoch}, discussion["last_sequence"], now)
            _advance_roster(conn, group, except_proposal=proposal_id)
            if proposal["kind"] == "join":
                conn.execute(
                    "UPDATE discussion_proposals SET state='accepted' WHERE id=?", (proposal_id,)
                )
            _event(conn, project, roster | {member}, now)
    if group and decision == "accept":
        from backend.services.discussion_disputes import refresh_reminders

        refresh_reminders(conn, project, now)
    _remember(conn, project, member, "decide", key, digest, proposal_id)
    return _proposal(conn, project, proposal_id, member, epoch, now)[1]


def history(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    *,
    before: int | None = None,
    limit: int = 30,
) -> list[dict]:
    member, _, _ = _actor(conn, project, actor)
    discussion, period = _access(conn, project, group, member)
    return _history_rows(
        conn, group, period, discussion["last_sequence"], before, min(max(limit, 1), 50)
    )


def _history_rows(
    conn: Connection,
    group: str,
    period: Row,
    last_sequence: int,
    before: int | None,
    limit: int,
) -> list[dict]:
    from backend.services import discussion_dialogue

    ceiling = period["ceiling"] if period["ceiling"] is not None else last_sequence
    hako = discussion_dialogue.installed(conn)
    author = "CASE WHEN m.is_hako=0 THEN m.author_id END" if hako else "m.author_id"
    kind = "CASE WHEN m.is_hako=1 THEN 'hako' ELSE 'participant' END" if hako else "'participant'"
    # Apply the page boundary after filtering, so hidden replies do not create
    # gaps, cursors or an indication of the number of unavailable messages.
    rows = conn.execute(
        f"""SELECT m.id,m.body,{author} AS author_id,m.created_at,{kind} AS author_kind,
                   m.reply_to
               FROM discussion_messages m
               WHERE m.discussion_id=? AND m.sequence>? AND m.sequence<=? AND m.sequence<?
               ORDER BY m.sequence DESC""",
        (group, period["floor"], ceiling, ceiling + 1 if before is None else before),
    )
    page = []
    for row in rows:
        item = dict(row)
        if item["author_kind"] == "hako" and not discussion_dialogue.answer_visible(
            conn, group, period, item["id"]
        ):
            continue
        if item["reply_to"] and not discussion_dialogue.accessible_message(
            conn, group, period, item["reply_to"]
        ):
            item["reply_to"] = None
        page.append(item)
        if len(page) == limit:
            break
    return page


def history_page(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    *,
    cursor: str | None = None,
    limit: int = 30,
) -> dict:
    member, _, epoch = _actor(conn, project, actor)
    discussion, period = _access(conn, project, group, member)
    limit = min(max(limit, 1), 50)
    scope = sync_feed.encode_cursor(
        conn,
        "discussion-history-scope",
        [project, group, member, epoch, period["id"], period["ceiling"]],
    )
    fingerprint = hashlib.sha256(scope.encode()).hexdigest()
    before = None
    if cursor:
        boundary = sync_feed.decode_cursor(conn, "discussion-history", cursor)
        if len(boundary) != 2 or boundary[0] != fingerprint or not isinstance(boundary[1], str):
            raise DomainError("cursor_invalid", "Позиция истории недействительна.")
        from backend.services import discussion_dialogue

        row = discussion_dialogue.accessible_message(conn, group, period, boundary[1])
        if row is None:
            raise DomainError("cursor_invalid", "Позиция истории недействительна.")
        before = row["sequence"]
    rows = _history_rows(conn, group, period, discussion["last_sequence"], before, limit + 1)
    next_cursor = (
        sync_feed.encode_cursor(conn, "discussion-history", [fingerprint, rows[limit - 1]["id"]])
        if len(rows) > limit
        else None
    )
    return {"messages": rows[:limit], "next_cursor": next_cursor}


def _text(body: str, maximum: int) -> str:
    result = body.strip()
    try:
        result.encode("utf-8")
    except UnicodeError:
        result = ""
    if not result or "\x00" in result or len(result) > maximum:
        raise DomainError("invalid_text", "Некорректный текст.", 422)
    return result


def append(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    key: str,
    body: str,
    *,
    expected_period: str,
    now: int,
    reply_to: str | None = None,
) -> str:
    member, _, _ = _actor(conn, project, actor)
    discussion, period = _access(conn, project, group, member)
    text = _text(body, 4000)
    if expected_period != period["id"]:
        raise DomainError("version_conflict", "Допуск изменился.")
    digest, earlier = _command(
        conn, project, member, "append", key, [group, period["id"], text, reply_to]
    )
    if earlier:
        return earlier
    if discussion["state"] != "active" or period["ceiling"] is not None:
        raise DomainError("discussion_read_only", "Обсуждение доступно только для чтения.")
    from backend.services import discussion_dialogue

    if reply_to and discussion_dialogue.accessible_message(conn, group, period, reply_to) is None:
        raise not_found("Сообщение")
    sequence = conn.execute(
        "UPDATE discussions SET last_sequence=last_sequence+1 WHERE id=? RETURNING last_sequence",
        (group,),
    ).fetchone()[0]
    message = str(uuid4())
    conn.execute(
        """INSERT INTO discussion_messages
           (id,discussion_id,project_id,sequence,author_id,body,reply_to,created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (message, group, project, sequence, member, text, reply_to, now),
    )
    _remember(conn, project, member, "append", key, digest, message)
    _event(
        conn,
        project,
        (m for m, p in _periods(conn, project, group).items() if p["ceiling"] is None),
        now,
    )
    return message


def _moderation_audit_installed(conn: Connection) -> bool:
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 30


def moderation_hold(conn: Connection) -> str:
    """Shared predicate for the group and private dispute views."""
    applies = "1"
    if _moderation_audit_installed(conn):
        applies = """(d.context IS NULL OR json_extract(d.context,'$.automatic_hold')=1
           OR r.verdict IN ('unjustified','insufficient') OR EXISTS (
               SELECT 1 FROM discussion_dispute_materials objection
               WHERE objection.dispute_id=d.id AND objection.kind='objection'))"""
    # A new reviewer must not erase a previous 'insufficient' verdict.
    if _moderation_audit_installed(conn):
        applies = f"""({applies} OR EXISTS (
            SELECT 1 FROM discussion_dispute_rounds old WHERE old.dispute_id=d.id
            AND json_extract(old.record,'$.verdict')='insufficient'
        ))"""
    return f"(r.verdict IS NOT 'justified' AND s.dispute_id IS NULL AND {applies})"


def _problem_rooms(conn: Connection, group: str) -> list[str]:
    """Only for enforcing shared prohibitions. Never an audience for content."""
    if conn.execute("PRAGMA user_version").fetchone()[0] < 35:
        return [group]
    return [
        row[0]
        for row in conn.execute(
            """SELECT related.id FROM discussions target
               JOIN problem_identity a ON a.id=target.issue_id
               JOIN problem_identity b ON b.project_id=a.project_id
                   AND b.canonical_id=a.canonical_id
               JOIN discussions related ON related.issue_id=b.id
               WHERE target.id=? AND target.project_id=related.project_id""",
            (group,),
        )
    ]


def _unsettled_removals(conn: Connection, group: str) -> list:
    return conn.execute(
        f"""SELECT d.target_id,r.verdict FROM discussion_moderation d
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           LEFT JOIN discussion_dispute_settlements s ON s.dispute_id=d.id
           WHERE d.discussion_id IN (SELECT value FROM json_each(?)) AND {moderation_hold(conn)}""",
        (encode(_problem_rooms(conn, group)),),
    ).fetchall()


def _held(conn: Connection, group: str) -> bool:
    return bool(_unsettled_removals(conn, group))


def _unresolved_exclusion(conn, group):
    # A force-empty archive has stricter restoration rules than a close round.
    # This never adds a new reason for an automatic voting hold.
    return (
        conn.execute(
            """SELECT 1 FROM discussion_moderation d
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           LEFT JOIN discussion_dispute_settlements s ON s.dispute_id=d.id
           WHERE d.discussion_id=? AND s.dispute_id IS NULL
             AND (r.verdict IS NULL OR r.verdict='insufficient') LIMIT 1""",
            (group,),
        ).fetchone()
        is not None
    )


def _can_reopen(conn: Connection, group: str, accepting) -> bool:
    restricted = conn.execute("SELECT state FROM discussions WHERE id=?", (group,)).fetchone()
    if restricted and restricted[0] == "restricted" and _unresolved_exclusion(conn, group):
        return False
    return all(
        verdict == "unjustified" and target in accepting
        for target, verdict in _unsettled_removals(conn, group)
    )


def _advance_roster(conn: Connection, group: str, *, except_proposal: str = "") -> None:
    conn.execute("UPDATE discussions SET roster_version=roster_version+1 WHERE id=?", (group,))
    conn.execute(
        """UPDATE discussion_proposals SET state='stale'
           WHERE discussion_id=? AND state='pending' AND id<>?""",
        (group, except_proposal),
    )
    conn.execute(
        """UPDATE discussion_proposals SET version=version+1
           WHERE discussion_id=? AND state='accepted' AND kind IN ('create','reopen')""",
        (group,),
    )


def _archive(conn: Connection, group: str) -> None:
    conn.execute("UPDATE discussions SET state='archived' WHERE id=?", (group,))
    conn.execute(
        """UPDATE discussion_proposals SET state='stale'
           WHERE discussion_id=? AND state='accepted' AND kind IN ('create','reopen')""",
        (group,),
    )
    conn.execute(
        """UPDATE discussion_periods SET ceiling=(SELECT last_sequence FROM discussions WHERE id=?)
           WHERE discussion_id=? AND ended_reason IS NULL AND ceiling IS NULL""",
        (group, group),
    )


def propose_change(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    key: str,
    *,
    kind: str,
    now: int,
    expected_roster_version: int,
    target: str | None = None,
    ttl: int | None = None,
) -> str:
    """Open a join invitation or a unanimous close round."""
    member, _, epoch = _actor(conn, project, actor)
    discussion, period = _access(conn, project, group, member)
    if (
        kind not in {"join", "close"}
        or (kind == "join") != (target is not None)
        or (ttl is not None and ttl <= 0)
    ):
        raise DomainError("invalid_proposal", "Некорректное предложение.", 422)
    digest, earlier = _command(
        conn,
        project,
        member,
        "propose_change",
        key,
        [
            group,
            kind,
            target,
            expected_roster_version,
            ttl if ttl is not None else DEFAULT_TTL_SECONDS,
            epoch,
        ],
    )
    if earlier:
        return earlier
    if discussion["state"] != "active" or period["ceiling"] is not None:
        raise DomainError("discussion_read_only", "Обсуждение доступно только для чтения.")
    if discussion["roster_version"] != expected_roster_version:
        raise DomainError("version_conflict", "Состав обсуждения изменился.")
    roster = {
        m: p["membership_epoch"]
        for m, p in _periods(conn, project, group).items()
        if p["ceiling"] is None
    }
    if kind == "close":
        if _held(conn, group):
            raise DomainError("moderation_pending", "Закрытие ожидает разбора модерации.")
        recipients = roster
    else:
        team = _team(conn, project)
        if target not in team or target in roster:
            raise not_found("Участник")
        _require_admission(conn, project, group, (target,))
        previous = conn.execute(
            """SELECT b.decision FROM discussion_ballots b
               JOIN discussion_proposals q ON q.id=b.proposal_id
               WHERE q.discussion_id=? AND q.expires_at>? AND
                 ((q.kind='join' AND q.roster_version=?) OR
                  (q.kind IN ('create','reopen') AND q.state='accepted'))
                 AND b.member_id=? AND b.membership_epoch=? AND b.invalidated=0
               ORDER BY q.rowid DESC LIMIT 1""",
            (group, now, expected_roster_version, target, team[target]),
        ).fetchone()
        if previous is not None and previous[0] in {"refuse", "defer"}:
            raise DomainError("invitation_not_repeated", "Повторное приглашение недоступно.")
        # Rejoining the project never revives a pending invitation from a former membership.
        conn.execute(
            """UPDATE discussion_proposals AS p SET state='stale'
               WHERE discussion_id=? AND kind='join' AND state='pending' AND EXISTS (
                 SELECT 1 FROM discussion_ballots b WHERE b.proposal_id=p.id
                 AND b.member_id=? AND (b.invalidated=1 OR b.membership_epoch<>?))""",
            (group, target, team[target]),
        )
        recipients = {target: team[target]}
    scope_key = group if target is None else f"{group}:{target}"
    conn.execute(
        """UPDATE discussion_proposals SET state='expired' WHERE project_id=? AND kind=?
           AND scope_key=? AND state='pending' AND expires_at<=?""",
        (project, kind, scope_key, now),
    )
    prior = conn.execute(
        """SELECT id FROM discussion_proposals
           WHERE project_id=? AND kind=? AND scope_key=? AND state='pending'""",
        (project, kind, scope_key),
    ).fetchone()
    proposal = prior[0] if prior else str(uuid4())
    _remember(conn, project, member, "propose_change", key, digest, proposal)
    if prior:
        return proposal
    conn.execute(
        """INSERT INTO discussion_proposals
           (id,project_id,issue_id,discussion_id,kind,state,author_id,author_epoch,
            scope_key,roster_version,expires_at)
           VALUES (?,?,?,?,?,'pending',?,?,?,?,?)""",
        (
            proposal,
            project,
            discussion["issue_id"],
            group,
            kind,
            member,
            epoch,
            scope_key,
            expected_roster_version,
            now + (discussion_ttl_seconds() if ttl is None else ttl),
        ),
    )
    conn.executemany(
        "INSERT INTO discussion_ballots (proposal_id,project_id,member_id,membership_epoch) "
        "VALUES (?,?,?,?)",
        [
            (proposal, project, target_id, target_epoch)
            for target_id, target_epoch in recipients.items()
        ],
    )
    _event(conn, project, recipients, now)
    return proposal


def _check_responsibility_change(conn, project, group, target, decision):
    matched = conn.execute(
        """SELECT 1 FROM discussions g JOIN task_blockers b
             ON b.id=g.issue_id AND b.project_id=g.project_id
           JOIN governance_proposals p ON p.project_id=g.project_id
           JOIN task_assignments a ON a.task_id=b.task_id AND a.project_id=b.project_id
           JOIN membership_events e ON e.id=(
               SELECT change.id FROM membership_events change
               WHERE change.project_id=g.project_id AND change.kind='task_assignment_changed'
                 AND json_extract(change.details,'$.task_id')=b.task_id
               ORDER BY change.rowid DESC LIMIT 1
           )
           WHERE g.id=? AND g.project_id=? AND p.id=? AND p.status='accepted'
             AND p.kind IN ('responsibility','replan') AND p.result_ref=b.task_id
             AND json_extract(p.payload,'$.task_id')=b.task_id
             AND a.ended=0 AND a.membership_id<>?
             AND a.membership_id=json_extract(p.payload,'$.recipient_id')
             AND json_extract(e.details,'$.previous_membership_id')=?
             AND json_extract(e.details,'$.membership_id')=a.membership_id
             AND json_extract(e.details,'$.governance_decision_id')=p.id""",
        (group, project, decision, target, target),
    ).fetchone()
    if not matched:
        raise DomainError(
            "responsibility_change_required", "Укажите действующее подтверждённое переназначение."
        )


def _moderation_context(conn: Connection, group: str, target: str, now: int, basis, decision):
    group_state = conn.execute(
        "SELECT roster_version FROM discussions WHERE id=?", (group,)
    ).fetchone()
    closing = conn.execute(
        """SELECT p.id,p.version FROM discussion_proposals p
           WHERE p.discussion_id=? AND p.kind='close' AND p.state='pending'
             AND p.roster_version=? AND p.expires_at>?""",
        (group, group_state[0], now),
    ).fetchone()
    votes = {}
    if closing:
        votes = {
            member: decision
            for member, decision in conn.execute(
                """SELECT member_id,decision FROM discussion_ballots
                   WHERE proposal_id=? AND invalidated=0 ORDER BY member_id""",
                (closing[0],),
            )
        }
    previously_refused = (
        "b.expressed_dissent=1"
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 34
        else "b.decision='refuse'"
    )
    dissent = (
        conn.execute(
            f"""SELECT 1 FROM discussion_ballots b
           JOIN discussion_proposals p ON p.id=b.proposal_id
           JOIN project_memberships original ON original.id=b.member_id
           JOIN project_memberships subject ON subject.user_id=original.user_id
               AND subject.project_id=p.project_id
           WHERE p.discussion_id=? AND p.kind='close' AND subject.id=?
             AND {previously_refused} LIMIT 1""",
            (group, target),
        ).fetchone()
        is not None
    )
    return {
        "basis": basis,
        "roster_version": group_state[0],
        "close_round_version": closing[1] if closing else None,
        "close_ballots": {
            decision or "unanswered": sum(value == decision for value in votes.values())
            for decision in ("accept", "refuse", "defer", "withdraw", None)
        },
        "excluded_vote": votes.get(target),
        "recorded_dissent": dissent,
        "automatic_hold": bool(closing or dissent),
        "responsibility_decision_id": decision,
    }


def _end_period(
    conn: Connection,
    project: str,
    period: Row,
    author: str,
    reason: str | None,
    now: int,
    basis: str | None = None,
    decision: str | None = None,
) -> None:
    group = period["discussion_id"]
    target = period["member_id"]
    audit = None
    if reason is not None and basis is not None and _moderation_audit_installed(conn):
        audit = _moderation_context(conn, group, target, now, basis, decision)
    conn.execute(
        "UPDATE discussion_periods SET ended_reason=? WHERE id=?",
        ("removed" if reason is not None else "left", period["id"]),
    )
    if reason is not None:
        dispute = str(uuid4())
        conn.execute(
            """INSERT INTO discussion_moderation
               (id,discussion_id,project_id,target_id,author_id,reason,occurred_at)
               VALUES (?,?,?,?,?,?,?)""",
            (dispute, group, project, target, author, reason, now),
        )
        if audit is not None:
            conn.execute(
                "UPDATE discussion_moderation SET context=? WHERE id=?", (encode(audit), dispute)
            )
    conn.execute(
        """UPDATE discussion_ballots SET invalidated=1 WHERE member_id=? AND proposal_id IN
           (SELECT id FROM discussion_proposals WHERE discussion_id=?)""",
        (target, group),
    )
    if reason is None and period["ceiling"] is not None:
        # Relinquishing an old read-only slice is not a change to the live electorate.
        _event(conn, project, [target], now)
        return
    _advance_roster(conn, group)
    periods = _periods(conn, project, group)
    state = conn.execute("SELECT state FROM discussions WHERE id=?", (group,)).fetchone()[0]
    if state == "active" and not any(period["ceiling"] is None for period in periods.values()):
        if reason is not None or _held(conn, group) or _unresolved_exclusion(conn, group):
            conn.execute("UPDATE discussions SET state='restricted' WHERE id=?", (group,))
        else:
            _archive(conn, group)
    # The outgoing participant also needs to discard cached history and cursors.
    _event(conn, project, {m for m, p in periods.items() if p["ceiling"] is None} | {target}, now)
    if reason is not None:
        from backend.services.discussion_disputes import refresh_reminders

        refresh_reminders(conn, project, now)


def leave_or_remove(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    key: str,
    *,
    target: str | None = None,
    reason: str | None = None,
    expected_period: str,
    now: int,
    basis: str | None = None,
    decision: str | None = None,
) -> None:
    conn.row_factory = Row
    member, role, epoch = governance_policy.identity(conn, project, actor)
    target_id = target if target is not None else member
    delegated = False
    if target is not None:
        authority = governance_policy.read(conn, project, now)
        delegated = authority.coordinator == member and "moderate_discussion" in authority.actions
        if not delegated:
            if role != "teamlead" or member == target:
                raise not_found("Обсуждение")
            governance_policy.require_direct(conn, project, actor)
    elif role not in {"member", "teamlead"}:
        raise not_found("Обсуждение")
    if target is not None and member == target:
        raise DomainError("invalid_moderation_target", "Для выхода используйте личный допуск.", 422)
    if (target is None) != (reason is None) or (target is None) != (basis is None):
        raise DomainError("moderation_reason_required", "Укажите причину исключения.", 422)
    arguments = [group, target_id, expected_period, reason, epoch]
    if decision is not None:
        arguments.append(decision)
    digest, earlier = _command(conn, project, member, "departure", key, arguments)
    if earlier:
        return
    if not delegated:
        _, moderator_period = _access(conn, project, group, member)
        if target is not None and moderator_period["ceiling"] is not None:
            raise not_found("Обсуждение")
    discussion, period = _access(conn, project, group, target_id)
    if target is not None and (discussion["state"] != "active" or period["ceiling"] is not None):
        raise not_found("Обсуждение")
    if expected_period != period["id"]:
        raise DomainError("version_conflict", "Допуск изменился.")
    if basis == "responsibility_change":
        _check_responsibility_change(conn, project, group, target_id, decision)
    _end_period(
        conn,
        project,
        period,
        member,
        _text(reason, 1000) if reason is not None else None,
        now,
        basis,
        decision,
    )
    _remember(conn, project, member, "departure", key, digest, group)


def end_project_membership(
    conn: Connection,
    project: str,
    target: str,
    author: str,
    *,
    forced: bool,
    now: int,
) -> None:
    conn.row_factory = Row
    for period in conn.execute(
        """SELECT * FROM discussion_periods
           WHERE project_id=? AND member_id=? AND ended_reason IS NULL""",
        (project, target),
    ).fetchall():
        _end_period(
            conn,
            project,
            period,
            author,
            "Прекращение членства в проекте." if forced else None,
            now,
            "project_exclusion" if forced else None,
        )


def refresh_project_roles(conn: Connection, project: str, members: tuple[str, ...]) -> None:
    """Preserve continuous access on transfer between the two writable team roles."""
    team = _team(conn, project)
    groups = set()
    for member in members:
        groups.update(
            row[0]
            for row in conn.execute(
                """UPDATE discussion_periods SET membership_epoch=?
                   WHERE project_id=? AND member_id=? AND ended_reason IS NULL
                   RETURNING discussion_id,ceiling""",
                (team[member], project, member),
            )
            if row[1] is None
        )
    for group in groups:
        _advance_roster(conn, group)


def cancel_proposal(
    conn: Connection,
    project: str,
    actor: str,
    proposal_id: str,
    key: str,
    *,
    expected_version: int,
    now: int,
) -> None:
    member, _, epoch = _actor(conn, project, actor)
    row = conn.execute(
        """SELECT * FROM discussion_proposals
           WHERE id=? AND project_id=? AND author_id=? AND author_epoch=?""",
        (proposal_id, project, member, epoch),
    ).fetchone()
    if row is None or _server_proposal(conn, row):
        raise not_found("Предложение")
    digest, earlier = _command(
        conn, project, member, "cancel_proposal", key, [proposal_id, epoch, expected_version]
    )
    if earlier:
        return
    if row["state"] != "pending" or row["version"] != expected_version or row["expires_at"] <= now:
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    current = _team(conn, project)
    recipients = [
        target
        for target, version in conn.execute(
            "SELECT member_id,membership_epoch FROM discussion_ballots WHERE proposal_id=?",
            (proposal_id,),
        )
        if current.get(target) == version
    ]
    conn.execute(
        "UPDATE discussion_proposals SET state='canceled',version=version+1 WHERE id=?",
        (proposal_id,),
    )
    _remember(conn, project, member, "cancel_proposal", key, digest, proposal_id)
    _event(conn, project, recipients, now)


def archive_version(conn, group, period=None):
    """Expose only the frozen close round that this continuous reader approved."""
    if period is None:
        return conn.execute(
            """SELECT max(roster_version)+1 FROM discussion_proposals
               WHERE discussion_id=? AND kind='close' AND state='accepted'""",
            (group,),
        ).fetchone()[0]
    return conn.execute(
        """SELECT max(p.roster_version)+1 FROM discussion_proposals p
           JOIN discussion_ballots b ON b.proposal_id=p.id
           WHERE p.discussion_id=? AND p.kind='close' AND p.state='accepted'
             AND b.member_id=? AND b.decision='accept' AND b.invalidated=0""",
        (group, period["member_id"]),
    ).fetchone()[0]


def _group_preview(conn: Connection, discussion: Row, period: Row, role: str) -> dict:
    ongoing = discussion["state"] == "active" and period["ceiling"] is None
    status = discussion["state"] if ongoing else "archived"
    hold = _held(conn, discussion["id"]) if ongoing else None
    actions = ["leave"]
    if ongoing:
        actions += ["message", "invite"]
        if not hold:
            actions.append("propose_close")
        if (
            sum(
                p["ceiling"] is None
                for p in _periods(conn, discussion["project_id"], discussion["id"]).values()
            )
            == 1
        ):
            actions.append("open_private_dialogue")
        if role == "teamlead":
            explicit = governance_policy.explicit(conn, discussion["project_id"])
            if not explicit or explicit[1] in {"teamlead", "solo"}:
                actions.append("remove")
    return {
        "group_id": discussion["id"],
        "problem_id": discussion["issue_id"],
        "admission_id": period["id"],
        "version": discussion["roster_version"]
        if ongoing
        else archive_version(conn, discussion["id"], period),
        "status": status,
        "hold": hold,
        "allowed_actions": actions,
    }


def group_view(conn: Connection, project: str, actor: str, group: str) -> dict:
    member, role, _ = _actor(conn, project, actor)
    row, period = _access(conn, project, group, member)
    return _group_preview(conn, row, period, role)


def list_groups(conn: Connection, project: str, actor: str, limit: int, offset: int) -> list:
    member, role, epoch = _actor(conn, project, actor)
    visible = conn.execute(
        """SELECT g.id FROM discussions g JOIN discussion_periods p ON p.discussion_id=g.id
           WHERE g.project_id=? AND p.member_id=? AND p.membership_epoch=?
             AND p.ended_reason IS NULL
           ORDER BY p.rowid DESC LIMIT ? OFFSET ?""",
        (project, member, epoch, limit, offset),
    ).fetchall()
    return [_group_preview(conn, *_access(conn, project, row[0], member), role) for row in visible]


def list_proposals(conn: Connection, project: str, actor: str, now: int, limit: int, offset: int):
    member, _, epoch = _actor(conn, project, actor)
    visible = conn.execute(
        """SELECT p.id FROM discussion_proposals p
           JOIN discussion_ballots b ON b.proposal_id=p.id
           WHERE p.project_id=? AND b.member_id=? AND b.membership_epoch=? AND b.invalidated=0
           ORDER BY p.rowid DESC LIMIT ? OFFSET ?""",
        (project, member, epoch, limit, offset),
    ).fetchall()
    return [_proposal(conn, project, row[0], member, epoch, now)[1] for row in visible]


def active_roster(conn: Connection, project: str, actor: str, group: str) -> list:
    member, role, _ = _actor(conn, project, actor)
    discussion, period = _access(conn, project, group, member)
    if discussion["state"] != "active" or period["ceiling"] is not None:
        return []
    return [
        {"membership_id": member_id, "admission_id": entry["id"] if role == "teamlead" else None}
        for member_id, entry in sorted(_periods(conn, project, group).items())
        if entry["ceiling"] is None
    ]


def revise_proposal(
    conn: Connection,
    project: str,
    actor: str,
    proposal_id: str,
    key: str,
    *,
    expected_version: int,
    invitees: set[str],
    join_self: bool,
    now: int,
) -> dict:
    member, _, epoch = _actor(conn, project, actor)
    row, view = _proposal(conn, project, proposal_id, member, epoch, now)
    if _server_proposal(conn, row) or row["author_id"] != member or row["author_epoch"] != epoch:
        raise not_found("Предложение")
    digest, earlier = _command(
        conn,
        project,
        member,
        "revise_proposal",
        key,
        [proposal_id, expected_version, sorted(invitees), join_self, epoch],
    )
    if earlier:
        return view
    if row["kind"] not in {"create", "reopen"} or view["state"] != "pending":
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    if row["version"] != expected_version:
        raise DomainError("version_conflict", "Предложение изменилось.")
    _issue(conn, project, row["issue_id"])
    team = _team(conn, project)
    if not invitees <= team.keys() or not (invitees - {member}):
        raise DomainError("invalid_recipients", "Выберите участников команды.", 422)
    before = {
        row[0]
        for row in conn.execute(
            "SELECT member_id FROM discussion_ballots WHERE proposal_id=? AND invalidated=0",
            (proposal_id,),
        )
    }
    targets = _invitees(conn, project, row["issue_id"], invitees | {member})
    if not targets or (
        row["discussion_id"] and not _can_reopen(conn, row["discussion_id"], targets)
    ):
        raise DomainError("proposal_not_open", "Предложение больше не принимает решения.")
    if before == targets and (view["decision"] == "accept") == join_self:
        _remember(conn, project, member, "revise_proposal", key, digest, proposal_id)
        return view
    conn.execute(
        "UPDATE discussion_proposals SET version=version+1 WHERE id=? AND version=?",
        (proposal_id, expected_version),
    )
    conn.execute("DELETE FROM discussion_ballots WHERE proposal_id=?", (proposal_id,))
    conn.executemany(
        "INSERT INTO discussion_ballots "
        "(proposal_id,project_id,member_id,membership_epoch,decision,version) VALUES (?,?,?,?,?,?)",
        [
            (
                proposal_id,
                project,
                target,
                team[target],
                "accept" if target == member and join_self else None,
                int(target == member and join_self),
            )
            for target in targets
        ],
    )
    _remember(conn, project, member, "revise_proposal", key, digest, proposal_id)
    _event(conn, project, (before | targets) & team.keys(), now)
    return _proposal(conn, project, proposal_id, member, epoch, now)[1]
