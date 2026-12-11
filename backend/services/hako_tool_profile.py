"""Private tool status declares availability and access without estimating service quotas."""

from sqlite3 import Connection

from backend.ai.hako_tools import ALIASES, resolve_tool
from backend.services.errors import DomainError


def declarations(conn: Connection, member: str, epoch: int) -> list[dict]:
    if conn.execute("PRAGMA user_version").fetchone()[0] < 25:
        return []
    return [
        {
            "id": id_,
            "availability": available,
            "access": access,
            "version": version,
            "recorded_at": at,
            "basis": "declared",
        }
        for id_, available, access, version, at in conn.execute(
            """SELECT tool_id,availability,access,version,recorded_at
               FROM hako_tool_profiles WHERE member_id=? AND membership_epoch=? ORDER BY tool_id""",
            (member, epoch),
        )
    ]


def profile(conn: Connection, member: str, epoch: int) -> list[dict]:
    current = {row["id"]: row for row in declarations(conn, member, epoch)}
    return [
        current.get(
            identifier,
            {
                "id": identifier,
                "availability": "unknown",
                "access": "unknown",
                "version": 0,
                "recorded_at": None,
                "basis": "unknown",
            },
        )
        for identifier in sorted(ALIASES)
    ]


def change(conn: Connection, member: str, epoch: int, name: str, body, now: int) -> dict:
    identifier = resolve_tool(name)
    if identifier is None:
        raise DomainError("package_tool_unknown", "Уточните инструмент.", 422)
    before = next(item for item in profile(conn, member, epoch) if item["id"] == identifier)
    if before["version"] != body.expected_version:
        # A concurrent change can express the same choice. A repeat has no side effects.
        if (
            before["version"] == body.expected_version + 1
            and before["availability"] == body.availability
            and before["access"] == body.access
        ):
            return before
        raise DomainError("version_conflict", "Профиль инструмента изменился.")
    version = before["version"] + 1
    conn.execute(
        """INSERT INTO hako_tool_profiles VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(member_id,membership_epoch,tool_id) DO UPDATE SET
               availability=excluded.availability,access=excluded.access,
               version=excluded.version,recorded_at=excluded.recorded_at""",
        (member, epoch, identifier, body.availability, body.access, version, now),
    )
    return {
        "id": identifier,
        "availability": body.availability,
        "access": body.access,
        "version": version,
        "recorded_at": now,
        "basis": "declared",
    }
