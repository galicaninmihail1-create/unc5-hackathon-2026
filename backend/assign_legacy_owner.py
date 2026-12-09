"""Assign ownership of an unclaimed project from a trusted local shell."""

import argparse
from pathlib import Path
from uuid import UUID, uuid4

from backend.database.store import Database


def assign_owner(database: Database, project_id: str, user_id: str) -> None:
    with database.transaction(write=True) as repo:
        conn = repo.connection
        if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
            raise ValueError("Проект не найден.")
        if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
            raise ValueError("Пользователь не найден.")
        if conn.execute(
            "SELECT 1 FROM project_memberships WHERE project_id = ?", (project_id,)
        ).fetchone():
            raise ValueError("Назначение возможно только для проекта без участников.")
        conn.execute(
            """INSERT INTO project_memberships (id, project_id, user_id, role)
               VALUES (?, ?, ?, 'teamlead')""",
            (str(uuid4()), project_id, user_id),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--project-id", type=UUID, required=True)
    parser.add_argument("--user-id", type=UUID, required=True)
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("Указанный файл базы не существует.")
    try:
        assign_owner(
            Database(str(args.database.resolve())), str(args.project_id), str(args.user_id)
        )
    except ValueError as exc:
        parser.error(str(exc))
    print("Владелец назначен.")


if __name__ == "__main__":
    main()
