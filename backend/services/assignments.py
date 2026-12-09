"""Stable project-scoped task assignments and departure handling."""

from sqlite3 import Connection

from backend.database.membership import record_event
from backend.services.errors import DomainError

Assignment = tuple[str | None, int, int]


def assignment_view(task: dict, row: Assignment | None = None) -> dict:
    member, ended, version = row or (None, 0, 0)
    done = task["status"] == "done"
    return task | {
        "assignee_membership_id": member if done or not ended else None,
        "assignment_version": version,
        "needs_assignment": not done and (member is None or bool(ended)),
    }


def assignments(conn: Connection, project: str) -> dict[str, Assignment]:
    return {
        task: (member, ended, version)
        for task, member, ended, version in conn.execute(
            """SELECT task_id, membership_id, ended, version FROM task_assignments
               WHERE project_id = ?""",
            (project,),
        )
    }


def assignment_for(conn: Connection, task_id: str) -> Assignment | None:
    return conn.execute(
        "SELECT membership_id, ended, version FROM task_assignments WHERE task_id = ?",
        (task_id,),
    ).fetchone()


def assign(
    conn: Connection,
    project: str,
    actor: str,
    task: str,
    member_id: str | None,
    expected_version: int,
) -> Assignment:
    previous, ended, version = assignment_for(conn, task) or (None, 0, 0)
    if version != expected_version:
        raise DomainError("version_conflict", "Назначение изменилось. Обновите задачу.")
    if (
        member_id is not None
        and not conn.execute(
            """SELECT 1 FROM project_memberships WHERE id = ? AND project_id = ?
           AND state = 'active' AND role IN ('teamlead', 'member')""",
            (member_id, project),
        ).fetchone()
    ):
        raise DomainError("invalid_assignee", "Исполнитель недоступен для этой задачи.", 422)
    if (member_id, 0) == (previous, ended) and version:
        return member_id, 0, version
    conn.execute(
        """INSERT INTO task_assignments VALUES (?, ?, ?, 0, ?)
           ON CONFLICT(task_id) DO UPDATE SET membership_id = excluded.membership_id,
               ended = 0, version = excluded.version""",
        (task, project, member_id, version + 1),
    )
    record_event(
        conn,
        project,
        actor,
        "task_assignment_changed",
        task_id=task,
        previous_membership_id=previous,
        membership_id=member_id,
    )
    return member_id, 0, version + 1


def end_assignments(conn: Connection, project: str, actor: str, member_id: str) -> None:
    closed = conn.execute(
        """UPDATE task_assignments SET ended = 1, version = version + 1
           WHERE project_id = ? AND membership_id = ? AND ended = 0 RETURNING task_id""",
        (project, member_id),
    ).fetchall()
    for (task,) in closed:
        record_event(
            conn, project, actor, "task_assignment_ended", task_id=task, membership_id=member_id
        )
