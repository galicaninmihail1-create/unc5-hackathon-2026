"""Human resolution of duplicate working problems without touching discussion history."""

from sqlite3 import Connection

from backend.ai.hako_context import check_material
from backend.services.errors import DomainError, not_found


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
    subjects = [{row[2], row[3]} - {None} for row in rows]
    if (
        not subjects[0] & subjects[1]
        and not conn.execute(
            """SELECT 1 FROM tasks a JOIN tasks b ON b.project_id=a.project_id
           JOIN json_each(a.data,'$.requirement_ids') x
           JOIN json_each(b.data,'$.requirement_ids') y ON x.value=y.value
           WHERE a.project_id=? AND a.id=? AND b.id=? LIMIT 1""",
            (project, retained[2], duplicate[2]),
        ).fetchone()
    ):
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


def apply(conn: Connection, project: str, payload: dict, decision: str) -> str:
    check_material(payload["reason"])
    retained, duplicate, _ = source(conn, project, payload)
    roots = (retained[0], duplicate[0])
    # Existing discussions keep their original history, access and disputes.
    active = conn.execute(
        """SELECT count(*) FROM discussions g JOIN problem_identity i ON i.id=g.issue_id
           WHERE g.project_id=? AND i.canonical_id IN (?,?)
             AND g.state IN ('active','restricted')""",
        (project, *roots),
    ).fetchone()[0]
    if active > 1:
        raise DomainError("invalid_problem_merge", "Основания объединения изменились.")
    conn.execute(
        "INSERT INTO problem_merges VALUES (?,?,?,?,?,?)",
        (project, duplicate[0], retained[0], duplicate[1], retained[1], decision),
    )
    conn.execute(
        """UPDATE discussion_proposals SET state='stale',version=version+1
           WHERE project_id=? AND kind IN ('create','reopen') AND state='pending'
             AND issue_id IN (SELECT id FROM problem_identity
                              WHERE project_id=? AND canonical_id=?)""",
        (project, project, retained[0]),
    )
    return retained[1]
