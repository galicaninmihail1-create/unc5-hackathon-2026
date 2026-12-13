"""Human resolution of duplicate working problems without touching discussion history."""

from sqlite3 import Connection

from backend.ai.hako_context import check_material
from backend.services.errors import DomainError, not_found


def related(conn: Connection, project: str, first: str, second: str) -> bool:
    """One working boundary for human confirmation and protection against copies."""
    return (
        conn.execute(
            """SELECT 1 FROM task_blockers a JOIN task_blockers b ON b.project_id=a.project_id
           WHERE a.project_id=? AND a.id=? AND b.id=? AND a.kind=b.kind AND (
               a.task_id=b.task_id OR a.task_id=b.related_task_id OR
               a.related_task_id=b.task_id OR a.related_task_id=b.related_task_id OR EXISTS (
                   SELECT 1 FROM tasks x JOIN tasks y ON y.project_id=x.project_id
                   JOIN json_each(x.data,'$.requirement_ids') r
                   JOIN json_each(y.data,'$.requirement_ids') s ON r.value=s.value
                   WHERE x.id=a.task_id AND y.id=b.task_id AND x.project_id=a.project_id)
           ) LIMIT 1""",
            (project, first, second),
        ).fetchone()
        is not None
    )


def source(conn: Connection, project: str, payload: dict) -> list:
    ids = (payload["retained_episode_id"], payload["duplicate_episode_id"])
    if ids[0] == ids[1]:
        raise DomainError("invalid_problem_merge", "Выберите два рабочих основания.", 422)
    rows = []
    for episode in ids:
        row = conn.execute(
            """SELECT i.canonical_id,i.episode_id,b.task_id,b.related_task_id,b.kind,
                      b.plan_id,json_extract(t.data,'$.version'),b.resolved_at
               FROM problem_identity i JOIN task_blockers b ON b.id=i.id
               JOIN plan_versions p ON p.id=b.plan_id
               JOIN tasks t ON t.id=b.task_id
               WHERE i.id=? AND i.project_id=? AND p.state='approved'""",
            (episode, project),
        ).fetchone()
        if row is None:
            raise not_found("Рабочая проблема")
        rows.append(list(row))
    retained, duplicate = rows
    if (
        retained[0] == duplicate[0]
        or retained[4:6] != duplicate[4:6]
        or any(
            row[1] != episode or row[7] is not None for row, episode in zip(rows, ids, strict=True)
        )
    ):
        raise DomainError("invalid_problem_merge", "Основания объединения изменились.")
    if not related(conn, project, *ids):
        raise DomainError("invalid_problem_merge", "Укажите связанные рабочие основания.")
    reports = [
        list(row)
        for row in conn.execute(
            """SELECT i.id,i.canonical_id,i.episode_id,b.resolved_at,
                      json_extract(t.data,'$.version')
               FROM problem_identity i JOIN task_blockers b ON b.id=i.id
               JOIN tasks t ON t.id=b.task_id
               WHERE i.project_id=? AND i.canonical_id IN (?,?)
               ORDER BY i.id""",
            (project, retained[0], duplicate[0]),
        )
    ]
    return [retained, duplicate, reports]


def _conflict():
    # A decision belongs to the project. Its public result never identifies a room,
    # an exclusion, a ballot, or even which side needs further action.
    return DomainError("invalid_problem_merge", "Основания объединения изменились.")


def _check_boundaries(conn: Connection, project: str, roots: tuple[str, str]) -> None:
    from backend.services import discussions

    # Only the existing unanimous round / lawful departure and dispute commands
    # can retire a room. A governance majority cannot choose which chat to close.
    rooms = conn.execute(
        """SELECT g.id,g.state,i.canonical_id
           FROM discussions g JOIN problem_identity i ON i.id=g.issue_id
           WHERE g.project_id=? AND i.canonical_id IN (?,?)""",
        (project, *roots),
    ).fetchall()
    live = [(room, root) for room, state, root in rooms if state in {"active", "restricted"}]
    if len(live) > 1:
        raise _conflict()
    if not live:
        return
    survivor, canonical = live[0]
    other = next((room for room, _, root in rooms if root != canonical), None)
    if other is None:
        return
    # An admission that predates the discovery of a duplicate must not
    # silently override an exclusion from the other canonical scope.
    for (member,) in conn.execute(
        """SELECT member_id FROM discussion_periods WHERE discussion_id=?
           AND ended_reason IS NULL AND ceiling IS NULL""",
        (survivor,),
    ):
        if not discussions._admission_allowed(conn, project, other, member):
            raise _conflict()
    if discussions._held(conn, other):
        raise _conflict()


def apply(conn: Connection, project: str, payload: dict, decision: str, now: int) -> str:
    from backend.services import discussions

    check_material(payload["reason"])
    retained, duplicate, _ = source(conn, project, payload)
    _check_boundaries(conn, project, (retained[0], duplicate[0]))
    conn.execute(
        "INSERT INTO problem_merges VALUES (?,?,?,?,?,?)",
        (project, duplicate[0], retained[0], duplicate[1], retained[1], decision),
    )
    stale = conn.execute(
        """UPDATE discussion_proposals SET state='stale',version=version+1
           WHERE project_id=? AND kind IN ('create','reopen') AND state='pending'
             AND issue_id IN (SELECT id FROM problem_identity
                              WHERE project_id=? AND canonical_id=?)
           RETURNING id""",
        (project, project, retained[0]),
    ).fetchall()
    team = discussions._team(conn, project)
    notify = set()
    for (proposal,) in stale:
        notify.update(
            member
            for member, epoch in conn.execute(
                """SELECT member_id,membership_epoch FROM discussion_ballots
                   WHERE proposal_id=? AND invalidated=0""",
                (proposal,),
            )
            if team.get(member) == epoch
        )
    # Late votes are also admissions. Revoke the invitation itself so an
    # excluded person can no longer learn the current audience from a replay.
    for group, proposal, member, epoch in conn.execute(
        """SELECT g.id,b.proposal_id,b.member_id,b.membership_epoch
           FROM discussion_ballots b JOIN discussion_proposals p ON p.id=b.proposal_id
           JOIN discussions g ON g.id=p.discussion_id
           JOIN problem_identity i ON i.id=g.issue_id
           WHERE p.project_id=? AND i.canonical_id=? AND b.invalidated=0
             AND p.state IN ('pending','accepted') AND p.kind IN ('join','create','reopen')
             AND b.decision IS NOT 'accept'""",
        (project, retained[0]),
    ).fetchall():
        if not discussions._admission_allowed(conn, project, group, member):
            conn.execute(
                "UPDATE discussion_ballots SET invalidated=1 WHERE proposal_id=? AND member_id=?",
                (proposal, member),
            )
            if team.get(member) == epoch:
                notify.add(member)
    discussions._event(conn, project, notify, now)
    return retained[1]
