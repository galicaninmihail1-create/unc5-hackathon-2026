"""Versioned discussion results with permissions inherited from declared sources."""

import hashlib
from sqlite3 import Connection, Row
from uuid import uuid4

from backend.services import discussion_excerpts, discussions
from backend.services.errors import DomainError, not_found


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _source(
    conn: Connection,
    project: str,
    group: str,
    reader: Row,
    kind: str,
    identifier: str,
) -> str:
    if kind == "excerpt":
        excerpt = discussion_excerpts.allowed_excerpt(
            conn, project, group, identifier, reader["id"]
        )
        if excerpt["purpose"] == "summary":
            return _digest(excerpt["body"])
    elif kind == "message":
        row = conn.execute(
            """SELECT body,sequence FROM discussion_messages
               WHERE project_id=? AND discussion_id=? AND id=? AND sequence>?""",
            (project, group, identifier, reader["floor"]),
        ).fetchone()
        if row and (reader["ceiling"] is None or row["sequence"] <= reader["ceiling"]):
            return _digest(row["body"])
    raise not_found("Основание сводки")


def _authorized_result(
    conn: Connection,
    project: str,
    group: str,
    period: Row,
    identifier: str,
) -> Row:
    root = None
    while identifier is not None:
        row = conn.execute(
            """SELECT d.* FROM discussion_results d JOIN discussion_result_audience a
               ON a.result_id=d.id WHERE d.id=? AND d.project_id=? AND d.discussion_id=?
               AND a.period_id=?""",
            (identifier, project, group, period["id"]),
        ).fetchone()
        if row is None:
            raise not_found("Сводка")
        sources = conn.execute(
            "SELECT kind,source_id,digest FROM discussion_result_sources WHERE result_id=?",
            (identifier,),
        ).fetchall()
        if not sources:
            raise not_found("Сводка")
        for basis in sources:
            try:
                current = _source(conn, project, group, period, basis["kind"], basis["source_id"])
            except DomainError:
                raise not_found("Сводка") from None
            if current != basis["digest"]:
                raise not_found("Сводка")
        if root is None:
            root = row
        identifier = row["supersedes"]
    return root


def publish(
    conn: Connection,
    project: str,
    actor: str,
    group: str,
    key: str,
    *,
    body: str,
    recipients: set[str],
    sources: set[tuple[str, str]],
    expected_roster_version: int,
    now: int,
    supersedes: str | None = None,
) -> str:
    """Save a human-authored result and verify its declared work sources for every reader."""
    member, _, _ = discussions._actor(conn, project, actor)
    discussion, period = discussions._access(conn, project, group, member)
    text = discussions._text(body, 4000)
    if not recipients or not (1 <= len(sources) <= 32):
        raise DomainError("invalid_summary_basis", "Выберите получателей и основания сводки.", 422)
    digest, earlier = discussions._command(
        conn,
        project,
        member,
        "publish_result",
        key,
        [
            group,
            period["id"],
            text,
            sorted(recipients),
            sorted(sources),
            expected_roster_version,
            supersedes,
        ],
    )
    if earlier:
        _authorized_result(conn, project, group, period, earlier)
        return earlier

    periods = discussions._periods(conn, project, group)
    if (
        discussion["roster_version"] != expected_roster_version
        or not recipients <= periods.keys()
        or member not in recipients
    ):
        raise DomainError("version_conflict", "Допуски получателей изменились.")
    if discussion["state"] == "restricted" or (
        discussion["state"] == "active" and period["ceiling"] is not None
    ):
        raise DomainError("discussion_read_only", "Изменение результата недоступно.")
    if discussion["state"] == "active" and any(
        periods[m]["ceiling"] is not None for m in recipients
    ):
        raise not_found("Получатель")
    if (
        supersedes is not None
        and conn.execute(
            "SELECT 1 FROM discussion_results WHERE supersedes=?", (supersedes,)
        ).fetchone()
    ):
        raise DomainError("version_conflict", "Сводка уже дополнена.")

    basis = {
        (kind, identifier): _source(conn, project, group, period, kind, identifier)
        for kind, identifier in sorted(sources)
    }
    for target in recipients:
        target_period = periods[target]
        if supersedes is not None:
            _authorized_result(conn, project, group, target_period, supersedes)
        for (kind, identifier), version in basis.items():
            if _source(conn, project, group, target_period, kind, identifier) != version:
                raise not_found("Основание сводки")
    result = str(uuid4())
    conn.execute(
        "INSERT INTO discussion_results VALUES (?,?,?,?,?,?,?)",
        (result, project, group, member, text, supersedes, now),
    )
    conn.executemany(
        "INSERT INTO discussion_result_sources VALUES (?,?,?,?)",
        [(result, kind, identifier, version) for (kind, identifier), version in basis.items()],
    )
    conn.executemany(
        "INSERT INTO discussion_result_audience VALUES (?,?)",
        [(result, periods[m]["id"]) for m in recipients],
    )
    discussions._remember(conn, project, member, "publish_result", key, digest, result)
    discussions._event(conn, project, recipients, now)
    return result


def read(conn: Connection, project: str, actor: str, group: str, identifier: str) -> dict:
    member, _, _ = discussions._actor(conn, project, actor)
    _, period = discussions._access(conn, project, group, member)
    item = _authorized_result(conn, project, group, period, identifier)
    return {key: item[key] for key in ("id", "body", "author_id", "supersedes", "created_at")}
