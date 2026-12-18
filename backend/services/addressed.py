"""Persist only recipient-specific invalidations, with a second ACL check at inbox read."""

from sqlite3 import Connection
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.database.store import encode
from backend.services import sync_publish


class Addressed:
    """Replace one channel's live notices. A stable cause doesn't increment the unread count."""

    def __init__(self, conn: Connection, project: str, channel: str, now: int, people: dict):
        self.conn = conn
        self.project = project
        self.channel = channel
        self.at = sync_publish.stamp()
        self.people = people
        self.keep = set()

    def send(
        self,
        member: str,
        kind: str,
        severity: str,
        source,
        *,
        task: str | None = None,
        affected=(),
        grant=None,
        until=None,
    ) -> None:
        person = self.people.get(member)
        if not person:
            return
        event_id = str(
            uuid5(
                NAMESPACE_URL,
                encode(
                    [
                        self.project,
                        self.channel,
                        member,
                        person[2],
                        grant,
                        kind,
                        source,
                        task,
                        sorted(affected),
                    ]
                ),
            )
        )
        self.keep.add(event_id)
        self.conn.execute(
            """INSERT OR IGNORE INTO addressed_access
               VALUES (?,?,?,?,?,?,?)""",
            (event_id, self.project, self.channel, member, person[1], grant, until),
        )
        sync_publish.addressed_notice(
            self.conn,
            self.project,
            member,
            person,
            event_id,
            kind,
            severity,
            self.at,
            task_id=task,
            affected=affected,
        )

    def finish(self) -> None:
        removed = self.conn.execute(
            """DELETE FROM addressed_access
               WHERE project_id=? AND channel=? AND event_id NOT IN (SELECT value FROM json_each(?))
               RETURNING event_id,member_id""",
            (self.project, self.channel, encode(sorted(self.keep))),
        ).fetchall()
        if not removed:
            return
        self.conn.executemany(
            "DELETE FROM notifications WHERE event_id=?", [(r[0],) for r in removed]
        )
        for member in {r[1] for r in removed} & self.people.keys():
            sync_publish.publish(
                self.conn,
                self.project,
                sync_publish.personal(member),
                "notifications_changed",
                None,
                None,
                None,
                str(uuid4()),
                self.at,
            )
