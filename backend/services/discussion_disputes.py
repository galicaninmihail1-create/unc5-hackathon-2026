"""Bilateral appointment of an independent discussion reviewer."""

import hashlib
import json
from sqlite3 import Connection, Row

from backend.database.defense import project_completed
from backend.database.governance import own_project
from backend.database.store import encode
from backend.services import discussion_basis, discussions, sync_publish
from backend.services.addressed import Addressed
from backend.services.errors import DomainError, not_found


def _independent(conn, member: str, group: str) -> str:
    coauthor = ""
    if discussion_basis.installed(conn):
        coauthor = f"""AND NOT EXISTS (
            SELECT 1 FROM discussion_moderation d0
            JOIN governance_proposals gp
              ON gp.id=json_extract(d0.context,'$.responsibility_decision_id')
            JOIN project_memberships pm ON pm.id={member}
            WHERE d0.discussion_id={group} AND (gp.author_id=pm.user_id OR EXISTS (
                SELECT 1 FROM governance_ballots gb WHERE gb.proposal_id=gp.id
                AND gb.member_id=pm.id AND gb.vote='yes'
            )))"""
    return f"""NOT EXISTS (
        SELECT 1 FROM discussion_periods p
        WHERE p.discussion_id={group} AND p.member_id={member}
    ) AND NOT EXISTS (
        SELECT 1 FROM discussion_moderation earlier
        WHERE earlier.discussion_id={group}
          AND {member} IN (earlier.author_id,earlier.target_id)
    ) {coauthor}"""


def _case(conn: Connection, project: str, user: str, dispute: str) -> Row:
    conn.row_factory = Row
    activity = (
        "coalesce((SELECT max(v.version) FROM discussion_review_actions v "
        "WHERE v.dispute_id=d.id),0)"
        if discussion_basis.installed(conn)
        else "0"
    )
    item = conn.execute(
        f"""SELECT d.*,author.user_id AS initiator,target.user_id AS subject,
                  r.candidate_id,r.proposed_by,r.version AS review_version,
                  max({activity},coalesce(r.version,0),coalesce((
                      SELECT max(m.version) FROM discussion_dispute_materials m
                      WHERE m.dispute_id=d.id),0)) AS version,
                  r.party_approved,r.candidate_accepted,
                  r.verdict,r.rationale,r.candidate_epoch,c.user_id AS reviewer,c.state,c.role,
                  coalesce(e.version,0) AS epoch,s.dispute_id IS NOT NULL AS settled,
                  {discussions.moderation_hold(conn)} AS active_hold,
                  EXISTS (SELECT 1 FROM discussion_dispute_materials m
                      WHERE m.dispute_id=d.id AND m.kind='decline') AS declined,
                  ({_independent(conn, "c.id", "d.discussion_id")}) AS independent
           FROM discussion_moderation d
           JOIN project_memberships author ON author.id=d.author_id
           JOIN project_memberships target ON target.id=d.target_id
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           LEFT JOIN discussion_dispute_settlements s ON s.dispute_id=d.id
           LEFT JOIN project_memberships c ON c.id=r.candidate_id
           LEFT JOIN sync_membership_epochs e ON e.membership_id=c.id
           WHERE d.id=? AND d.project_id=?""",
        (dispute, project),
    ).fetchone()
    if item is None or (
        user not in (item["initiator"], item["subject"]) and not _assigned(item, user)
    ):
        raise not_found("Разбор")
    return item


def _assigned(item: Row, user: str) -> bool:
    return (
        user == item["reviewer"]
        and item["state"] == "active"
        and item["candidate_epoch"] == item["epoch"]
        and item["role"] in {"mentor", "member", "teamlead"}
        and user not in (item["subject"], item["initiator"])
        and item["independent"]
    )


def _view(item: Row, user: str) -> dict:
    party = user in (item["initiator"], item["subject"])
    assigned = _assigned(item, item["reviewer"])
    status = item["verdict"]
    if status is None:
        status = "appointment_pending" if assigned else "open"
        if assigned and item["candidate_accepted"] and item["party_approved"]:
            status = "under_review"
    actions = []
    if party and (status == "open" or item["verdict"] == "insufficient"):
        actions.append("nominate")
    if item["verdict"] is None:
        if party and assigned and not item["party_approved"] and item["proposed_by"] != user:
            actions.append("approve")
        if _assigned(item, user):
            actions.append("recuse")
            if item["party_approved"]:
                actions.append("resolve" if item["candidate_accepted"] else "accept")
    if party and item["verdict"] not in {"justified", "unjustified"}:
        actions.append("submit_statement")
        if user == item["subject"]:
            actions.append("object")
    if item["verdict"] == "unjustified" and not item["settled"]:
        if user == item["subject"] and not item["declined"]:
            actions.append("decline_return")
        if user == item["initiator"] and item["declined"]:
            actions.append("settle")
    return {
        "dispute_id": item["id"],
        "version": item["version"] or 0,
        "status": status,
        "hold": bool(item["active_hold"]),
        "allowed_actions": actions,
        "candidate_id": item["candidate_id"] if assigned else None,
        "reason": item["reason"] if _assigned(item, user) and item["candidate_accepted"] else None,
    }


def list_for_user(conn: Connection, project: str, user: str, limit: int, offset: int) -> list:
    conn.row_factory = Row
    ids = conn.execute(
        f"""SELECT d.id FROM discussion_moderation d
           JOIN project_memberships a ON a.id=d.author_id
           JOIN project_memberships t ON t.id=d.target_id
           LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
           LEFT JOIN project_memberships c ON c.id=r.candidate_id
           LEFT JOIN sync_membership_epochs e ON e.membership_id=c.id
           WHERE d.project_id=? AND (a.user_id=? OR t.user_id=? OR (
                 c.user_id=? AND c.state='active' AND c.role IN ('mentor','member','teamlead')
                 AND r.candidate_epoch=coalesce(e.version,0)
                 AND {_independent(conn, "c.id", "d.discussion_id")}))
           ORDER BY d.rowid DESC LIMIT ? OFFSET ?""",
        (project, user, user, user, limit, offset),
    ).fetchall()
    return [_view(_case(conn, project, user, row[0]), user) for row in ids]


def read(conn: Connection, project: str, user: str, dispute: str) -> dict:
    item = _case(conn, project, user, dispute)
    view = _view(item, user)
    side = "subject" if user == item["subject"] else "initiator"
    view["materials"] = [
        dict(row)
        for row in conn.execute(
            """SELECT side,kind,body FROM discussion_dispute_materials WHERE dispute_id=?
               AND (side=? OR ?) ORDER BY version""",
            (
                dispute,
                side if user in (item["subject"], item["initiator"]) else None,
                _assigned(item, user) and item["candidate_accepted"],
            ),
        )
    ]
    if _assigned(item, user) and item["candidate_accepted"]:
        audit = item["context"] if "context" in item.keys() else None
        view["moderation_snapshot"] = json.loads(audit) if audit else None
        if discussion_basis.installed(conn):
            view["evidence"] = _evidence(conn, item)
    if "nominate" in view["allowed_actions"] and discussion_basis.installed(conn):
        view["suggested_reviewer_id"] = _suggest(conn, item)
    return view


def _candidate(conn: Connection, project: str, case: Row, member: str) -> int:
    candidate = conn.execute(
        f"""SELECT m.user_id,coalesce(e.version,0)
           FROM project_memberships m LEFT JOIN sync_membership_epochs e ON e.membership_id=m.id
           WHERE m.project_id=:project AND m.id=:member AND m.state='active'
             AND m.role IN ('mentor','member','teamlead')
             AND {_independent(conn, "m.id", ":discussion")}""",
        {"project": project, "member": member, "discussion": case["discussion_id"]},
    ).fetchone()
    if candidate is None or candidate[0] in (case["initiator"], case["subject"]):
        raise DomainError("reviewer_not_independent", "Выберите независимого участника.", 409)
    return candidate[1]


def _nominate(conn, item, actor, member, epoch, version, *, collective):
    dispute = item["id"]
    if item["review_version"] is not None:
        previous = conn.execute(
            "SELECT * FROM discussion_dispute_reviews WHERE dispute_id=?", (dispute,)
        ).fetchone()
        conn.execute(
            "INSERT INTO discussion_dispute_rounds VALUES (?,?,?)",
            (dispute, item["review_version"], encode(dict(previous))),
        )
    conn.execute(
        """INSERT INTO discussion_dispute_reviews
           (dispute_id,candidate_id,candidate_epoch,proposed_by,version,party_approved)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(dispute_id) DO UPDATE SET candidate_id=excluded.candidate_id,
               candidate_epoch=excluded.candidate_epoch,proposed_by=excluded.proposed_by,
               version=excluded.version,party_approved=excluded.party_approved,
               candidate_accepted=0,verdict=NULL,rationale=NULL""",
        (dispute, member, epoch, actor, version + 1, int(collective)),
    )


def can_propose_collective(conn, project, actor, dispute):
    item = _case(conn, project, actor, dispute)
    eligible_party = actor in (item["subject"], item["initiator"])
    valid_state = item["verdict"] is None or item["verdict"] == "insufficient"
    if not eligible_party or not valid_state:
        raise DomainError("moderation_action_unavailable", "Действие недоступно.", 403)
    return item


def _case_reference(conn, project, dispute):
    initiator = conn.execute(
        """SELECT m.user_id FROM discussion_moderation d
           JOIN project_memberships m ON m.id=d.author_id WHERE d.project_id=? AND d.id=?""",
        (project, dispute),
    ).fetchone()
    if initiator is None:
        raise not_found("Разбор")
    return _case(conn, project, initiator[0], dispute)


def collective_version(conn, project, dispute, candidate):
    old_factory = conn.row_factory
    try:
        item = _case_reference(conn, project, dispute)
        return [item["version"] or 0, _candidate(conn, project, item, candidate), item["verdict"]]
    finally:
        conn.row_factory = old_factory


def independent_electorate(conn, project, dispute, candidate):
    old_factory = conn.row_factory
    try:
        item = _case_reference(conn, project, dispute)
        _candidate(conn, project, item, candidate)
        return {
            row[0]
            for row in conn.execute(
                f"""SELECT m.id FROM project_memberships m
                    WHERE m.project_id=:project AND m.state='active'
                      AND m.role IN ('member','teamlead') AND m.id<>:candidate
                      AND {_independent(conn, "m.id", ":discussion")}""",
                {"project": project, "candidate": candidate, "discussion": item["discussion_id"]},
            )
        }
    finally:
        conn.row_factory = old_factory


def appoint_collectively(conn, project, dispute, candidate, expected, actor, now):
    old_factory = conn.row_factory
    try:
        item = can_propose_collective(conn, project, actor, dispute)
        if (item["version"] or 0) != expected:
            raise DomainError("version_conflict", "Разбор изменился.")
        epoch = _candidate(conn, project, item, candidate)
        _nominate(conn, item, actor, candidate, epoch, expected, collective=True)
        _event_record(conn, item, "elect", now)
        team = sync_publish.roster(conn, project)
        discussions._event(
            conn, project, set(team) & {item["author_id"], item["target_id"], candidate}, now
        )
    finally:
        conn.row_factory = old_factory


def _refresh_restrictions(conn, item, now):
    """Expire affected ballots, without forwarding a case or its author to another room."""
    project = item["project_id"]
    for room in discussions._problem_rooms(conn, item["discussion_id"]):
        state = conn.execute("SELECT state FROM discussions WHERE id=?", (room,)).fetchone()[0]
        if state == "archived" and room != item["discussion_id"]:
            continue
        if (
            state == "restricted"
            and not discussions._held(conn, room)
            and not discussions._unresolved_exclusion(conn, room)
        ):
            discussions._archive(conn, room)
        discussions._advance_roster(conn, room)
        periods = discussions._periods(conn, project, room)
        discussions._event(
            conn, project, {m for m, p in periods.items() if p["ceiling"] is None}, now
        )


def act(
    conn: Connection,
    project: str,
    user: str,
    dispute: str,
    key: str,
    *,
    action: str,
    expected_version: int,
    candidate: str | None = None,
    verdict: str | None = None,
    reason: str | None = None,
    now: int,
) -> dict:
    item = _case(conn, project, user, dispute)
    current = _view(item, user)
    arguments = [action, expected_version, candidate, verdict, reason]
    digest = hashlib.sha256(encode(arguments).encode()).hexdigest()
    prior = conn.execute(
        """SELECT digest FROM discussion_dispute_requests
           WHERE dispute_id=? AND user_id=? AND request_key=?""",
        (dispute, user, key),
    ).fetchone()
    if prior:
        if prior[0] != digest:
            raise DomainError("idempotency_conflict", "Ключ связан с другим запросом.")
        return read(conn, project, user, dispute)
    if action not in current["allowed_actions"]:
        raise DomainError("moderation_action_unavailable", "Действие недоступно.", 403)
    if current["version"] != expected_version:
        raise DomainError("version_conflict", "Разбор изменился.")
    if action in {"submit_statement", "object", "decline_return", "settle"}:
        next_version = expected_version + 1
        if action == "settle":
            conn.execute("INSERT INTO discussion_dispute_settlements VALUES (?,?)", (dispute, now))
            _refresh_restrictions(conn, item, now)
        else:
            kind = {
                "submit_statement": "statement",
                "object": "objection",
                "decline_return": "decline",
            }[action]
            side = "subject" if user == item["subject"] else "initiator"
            body = discussions._text(reason, 1000) if reason is not None else ""
            conn.execute(
                "INSERT INTO discussion_dispute_materials VALUES (?,?,?,?,?)",
                (dispute, next_version, side, kind, body),
            )
            if action == "object" and not item["active_hold"]:
                _refresh_restrictions(conn, item, now)
        conn.execute(
            "UPDATE discussion_dispute_reviews SET version=? WHERE dispute_id=?",
            (next_version, dispute),
        )
    elif action == "recuse":
        previous = conn.execute(
            "SELECT * FROM discussion_dispute_reviews WHERE dispute_id=?", (dispute,)
        ).fetchone()
        conn.execute(
            "INSERT INTO discussion_dispute_rounds VALUES (?,?,?)",
            (dispute, item["review_version"], encode(dict(previous))),
        )
        conn.execute("DELETE FROM discussion_dispute_reviews WHERE dispute_id=?", (dispute,))
    elif action == "nominate":
        if candidate is None:
            raise DomainError("moderation_candidate_required", "Укажите кандидата.", 422)
        epoch = _candidate(conn, project, item, candidate)
        _nominate(conn, item, user, candidate, epoch, expected_version, collective=False)
    else:
        member = item["candidate_id"]
        if _candidate(conn, project, item, member) != item["candidate_epoch"]:
            raise DomainError("version_conflict", "Полномочия кандидата изменились.")
        if action in {"approve", "accept"}:
            field = "party_approved" if action == "approve" else "candidate_accepted"
            conn.execute(
                f"UPDATE discussion_dispute_reviews SET {field}=1,version=version+1 "
                "WHERE dispute_id=?",
                (dispute,),
            )
        elif verdict in {"justified", "unjustified", "insufficient"} and reason is not None:
            conn.execute(
                """UPDATE discussion_dispute_reviews SET verdict=?,rationale=?,version=version+1
                   WHERE dispute_id=?""",
                (verdict, discussions._text(reason, 1000), dispute),
            )
            _refresh_restrictions(conn, item, now)
        else:
            raise DomainError("moderation_verdict_required", "Укажите решение и основание.", 422)
    conn.execute(
        "INSERT INTO discussion_dispute_requests VALUES (?,?,?,?)", (dispute, user, key, digest)
    )
    _event_record(conn, item, action, now)
    active = sync_publish.roster(conn, project)
    discussions._event(
        conn,
        project,
        set(active) & {item["author_id"], item["target_id"], candidate, item["candidate_id"]},
        now,
    )
    if action == "recuse":
        return {}
    return read(conn, project, user, dispute)


def _event_record(conn, item, action, now):
    if not discussion_basis.installed(conn):
        return
    conn.execute(
        "INSERT INTO discussion_review_actions VALUES (?,?,?,?)",
        (item["id"], (item["version"] or 0) + 1, action, now),
    )
    refresh_reminders(conn, item["project_id"], now)


def refresh_reminders(conn, project: str, now: int) -> None:
    """One private reminder per pending step. Time never releases a restriction."""
    if not discussion_basis.installed(conn):
        return
    people = sync_publish.roster(conn, project)
    notices = Addressed(conn, project, "moderation", now, people)
    if project_completed(conn, project):
        notices.finish()
        return
    delay = 86400 if own_project(conn, project) else 900
    previous = conn.row_factory
    try:
        cases = conn.execute(
            """SELECT d.id,g.state,coalesce(max(a.occurred_at),d.occurred_at),
                      (b.resolved_at IS NULL AND json_extract(t.data,'$.priority')='critical'
                       AND json_extract(t.data,'$.status') IN ('todo','in_progress'))
               FROM discussion_moderation d
               JOIN discussions g ON g.id=d.discussion_id
               LEFT JOIN task_blockers b ON b.id=g.issue_id
               LEFT JOIN tasks t ON t.id=b.task_id
               LEFT JOIN discussion_dispute_reviews r ON r.dispute_id=d.id
               LEFT JOIN discussion_dispute_settlements s ON s.dispute_id=d.id
               LEFT JOIN discussion_review_actions a ON a.dispute_id=d.id
               WHERE d.project_id=? AND r.verdict IS NOT 'justified' AND s.dispute_id IS NULL
               GROUP BY d.id""",
            (project,),
        ).fetchall()
        for dispute, state, at, critical in cases:
            if not critical and now < at + delay:
                continue
            item = _case_reference(conn, project, dispute)
            if not item["active_hold"] and state != "restricted":
                continue
            if item["verdict"] == "unjustified":
                targets = {item["author_id"] if item["declined"] else item["target_id"]}
            elif item["verdict"] == "insufficient" or not _assigned(item, item["reviewer"]):
                targets = {item["author_id"], item["target_id"]}
            elif not item["party_approved"]:
                targets = {
                    item["author_id"]
                    if item["subject"] == item["proposed_by"]
                    else item["target_id"]
                }
            else:
                targets = {item["candidate_id"]}
            for member in targets:
                notices.send(
                    member,
                    "moderation_critical" if critical else "moderation_reminder",
                    "critical" if critical else "warning",
                    [dispute, item["version"]],
                )
    finally:
        conn.row_factory = previous
    notices.finish()


def _suggest(conn, item):
    # A preference, never an appointment or a forced transfer of case material.
    row = conn.execute(
        f"""SELECT m.id FROM project_memberships m
            WHERE m.project_id=:project AND m.state='active'
             AND m.role IN ('mentor','member','teamlead')
             AND {_independent(conn, "m.id", ":discussion")}
             AND m.id IS NOT :previous AND NOT EXISTS (
                 SELECT 1 FROM discussion_dispute_rounds old WHERE old.dispute_id=:case
                 AND json_extract(old.record,'$.candidate_id')=m.id
             )
            ORDER BY m.role='mentor' DESC,m.rowid LIMIT 1""",
        {
            "project": item["project_id"],
            "discussion": item["discussion_id"],
            "previous": item["candidate_id"],
            "case": item["id"],
        },
    ).fetchone()
    return row[0] if row else None


def _evidence(conn, item):
    problem = conn.execute(
        """SELECT b.resolved_at IS NULL,json_extract(t.data,'$.priority')='critical'
           FROM discussions g JOIN task_blockers b ON b.id=g.issue_id
           JOIN tasks t ON t.id=b.task_id WHERE g.id=?""",
        (item["discussion_id"],),
    ).fetchone()
    return {
        "problem_open": bool(problem[0]) if problem else None,
        "critical_task": bool(problem[1]) if problem and problem[1] is not None else None,
        "prior_verdicts": [
            r[0]
            for r in conn.execute(
                """SELECT json_extract(record,'$.verdict') FROM discussion_dispute_rounds
               WHERE dispute_id=? AND json_extract(record,'$.verdict')='insufficient'
               ORDER BY version""",
                (item["id"],),
            )
        ],
        "moderation_bases": [
            r[0]
            for r in conn.execute(
                """SELECT json_extract(context,'$.basis') FROM discussion_moderation
               WHERE discussion_id=? AND target_id=? AND json_extract(context,'$.basis') IS NOT NULL
               ORDER BY rowid""",
                (item["discussion_id"], item["target_id"]),
            )
        ],
        "current_rationale": item["rationale"],
    }
