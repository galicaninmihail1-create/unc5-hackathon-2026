"""Private admission fingerprints. Proposal responses never expose these references."""

import hashlib

from backend.database.store import encode


def installed(conn):
    return conn.execute("PRAGMA user_version").fetchone()[0] >= 41


def _digest(conn, project, issue):
    source = conn.execute(
        """SELECT i.canonical_id,i.episode_id,b.plan_id,b.task_id,b.related_task_id,b.kind,
                  b.description,b.resolved_at,json_extract(t.data,'$.version'),
                  json_extract(other.data,'$.version')
           FROM problem_identity i JOIN task_blockers b ON b.id=i.id
           JOIN tasks t ON t.id=b.task_id AND t.project_id=b.project_id
           JOIN plan_versions p ON p.id=b.plan_id AND p.state='approved'
           LEFT JOIN tasks other ON other.id=b.related_task_id AND other.project_id=b.project_id
           WHERE b.id=? AND b.project_id=?""",
        (issue, project),
    ).fetchone()
    if not source or (source[4] and source[9] is None):
        return None
    references = [
        row[0]
        for row in conn.execute(
            """SELECT id FROM technical_revisions r
           WHERE project_id=? AND state='approved' AND EXISTS (
               SELECT 1 FROM json_tree(r.data) WHERE atom IN (?,?))
           ORDER BY id""",
            (project, source[3], source[4]),
        )
    ]
    return hashlib.sha256(encode([list(source), references]).encode()).hexdigest()


def remember(conn, project, issue, proposal):
    if installed(conn):
        conn.execute(
            "INSERT INTO discussion_admission_bases VALUES (?,?)",
            (proposal, _digest(conn, project, issue)),
        )


def current(conn, proposal):
    if not installed(conn) or proposal["kind"] not in {"create", "reopen"}:
        return True
    basis = conn.execute(
        "SELECT digest FROM discussion_admission_bases WHERE proposal_id=?", (proposal["id"],)
    ).fetchone()
    return basis is not None and basis[0] == _digest(
        conn, proposal["project_id"], proposal["issue_id"]
    )


def retire_changed(conn, project, issue):
    if not installed(conn):
        return
    conn.execute(
        """UPDATE discussion_proposals SET state='stale', version=version+1
           WHERE project_id=? AND issue_id=? AND state='pending' AND kind IN ('create','reopen')
             AND NOT EXISTS (SELECT 1 FROM discussion_admission_bases a
                  WHERE a.proposal_id=discussion_proposals.id AND a.digest=?)""",
        (project, issue, _digest(conn, project, issue)),
    )
