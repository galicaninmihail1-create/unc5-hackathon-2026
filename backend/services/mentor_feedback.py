"""Shared remarks on project work. Never infer a remark from a routed question or a chat."""

import json
from sqlite3 import Row
from uuid import uuid4

from backend.ai.hako_context import check_material
from backend.database.defense import project_completed
from backend.database.membership import record_event
from backend.database.planning import plan_version
from backend.services import governance_policy as policy
from backend.services import sync_publish
from backend.services.addressed import Addressed
from backend.services.errors import DomainError, not_found
from backend.services.verification import verification_context
from backend.services.work_support import digest


def rows(conn, project):
    if conn.execute("PRAGMA user_version").fetchone()[0] < 40:
        return []
    cursor = conn.cursor()
    cursor.row_factory = Row
    return cursor.execute(
        """SELECT f.*,coalesce(m.version,1) AS version, coalesce(m.state,'open') AS state
           FROM mentor_feedback f LEFT JOIN mentor_feedback_marks m
           ON m.feedback_id=f.id AND m.version=(
              SELECT max(version) FROM mentor_feedback_marks WHERE feedback_id=f.id)
           WHERE f.project_id=? ORDER BY f.rowid DESC""",
        (project,),
    ).fetchall()


class Feedback:
    def __init__(self, conn, project, now):
        self.conn, self.project, self.now = conn, project, now
        self.people = sync_publish.roster(conn, project)
        self.revision, self.requirements, self.tasks = verification_context(conn, project)
        self.complete = project_completed(conn, project)
        self.plan = plan_version(conn, project, state="approved")
        self.state = policy.read(conn, project, now)

    def scope(self, actor):
        member, role, epoch = policy.identity(self.conn, self.project, actor)
        access = role
        if role == "mentor":
            access = (
                "team"
                if policy.team_mentor(self.conn, self.project, member, epoch, self.now)
                else "task"
            )
        return member, access, epoch

    def includes(self, member, access, subject, target):
        if access != "task":
            return True
        return (
            subject == "task"
            and target in self.tasks
            and self.tasks[target]["reviewer_membership_id"] == member
        )

    def target(self, subject, target):
        plan = self.plan["id"] if self.plan else None
        if subject == "task" and target in self.tasks:
            task = self.tasks[target]
            return {"plan_id": plan, "task_version": task["version"]}, [task]
        if subject == "requirement" and target in self.requirements:
            return {"requirements_revision_id": self.revision}, [
                t for t in self.tasks.values() if target in t["requirement_ids"]
            ]
        if subject == "project" and target == self.project:
            return {"plan_id": plan, "requirements_revision_id": self.revision}, []
        if (
            subject == "milestone"
            and self.conn.execute(
                "SELECT 1 FROM plan_milestones WHERE plan_id=? AND project_id=? AND id=?",
                (plan, self.project, target),
            ).fetchone()
        ):
            return {"plan_id": plan}, [
                t for t in self.tasks.values() if t["milestone_id"] == target
            ]
        if subject == "stage":
            tasks = [t for t in self.tasks.values() if t["stage"] == target]
            if tasks:
                return {"plan_id": plan}, tasks
        return None, []

    def recipients(self, tasks):
        people = {
            m
            for t in tasks
            for m in [t["assignee_membership_id"], *t["additional_assignee_membership_ids"]]
            if m in self.people and self.people[m][1] in {"member", "teamlead"}
        }
        if self.state.mode in {"solo", "teamlead"}:
            people.add(self.state.leader)
        return people or set(policy.participants(self.conn, self.project))

    def view(self, row, member, access):
        current, tasks = self.target(row["subject"], row["target"])
        source = json.loads(row["source"])
        can_mark = (
            not self.complete
            and member in self.recipients(tasks)
            and access in {"teamlead", "member"}
        )
        return {
            "feedback_id": row["id"],
            "member_id": row["member_id"],
            "subject": row["subject"],
            "target": row["target"],
            "kind": row["kind"],
            "text": row["text"],
            "created_at": row["created_at"],
            "state": row["state"],
            "version": row["version"],
            "source": source,
            "source_current": current == source,
            "allowed_actions": [
                state
                for state in ("considered", "needs_decision")
                if can_mark and state != row["state"]
            ],
        }

    def visible(self, member, access):
        return [
            r
            for r in rows(self.conn, self.project)
            if self.includes(member, access, r["subject"], r["target"])
        ]

    def _active(self):
        if self.complete:
            raise DomainError("project_completed", "Проект завершён.")

    def create(self, actor, key, body):
        self._active()
        member, access, epoch = self.scope(actor)
        subject, target = body.subject, body.target
        if access not in {"task", "team"} or not self.includes(member, access, subject, target):
            raise not_found("Область ментора")
        check_material([body.text, body.target])
        fingerprint = digest(body.model_dump(mode="json"))
        for row in rows(self.conn, self.project):
            if (row["member_id"], row["epoch"], row["request_key"]) == (member, epoch, key):
                if row["digest"] != fingerprint:
                    raise DomainError("idempotency_conflict", "Ключ занят другим сообщением.")
                return self.view(row, member, access)
        source, _ = self.target(subject, target)
        if source is None:
            raise not_found("Область ментора")
        if source.get("task_version") != body.expected_task_version:
            raise DomainError("version_conflict", "Проверьте версию задачи.")
        self.conn.execute(
            """INSERT INTO mentor_feedback VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(uuid4()),
                self.project,
                member,
                epoch,
                key,
                fingerprint,
                body.kind,
                subject,
                target,
                json.dumps(source),
                body.text,
                self.now,
            ),
        )
        self.changed(subject, target)
        return self.view(rows(self.conn, self.project)[0], member, access)

    def mark(self, actor, identifier, key, body):
        self._active()
        member, access, epoch = self.scope(actor)
        row = next((r for r in self.visible(member, access) if r["id"] == identifier), None)
        if row is None:
            raise not_found("Комментарий")
        view = self.view(row, member, access)
        if not view["allowed_actions"]:
            raise not_found("Комментарий")
        prior = self.conn.execute(
            """SELECT feedback_id,version,state FROM mentor_feedback_marks
               WHERE project_id=? AND member_id=? AND epoch=? AND request_key=?""",
            (self.project, member, epoch, key),
        ).fetchone()
        if prior:
            if tuple(prior) != (identifier, body.expected_version + 1, body.state):
                raise DomainError("idempotency_conflict", "Ключ связан с другой отметкой.")
            return view
        if view["version"] != body.expected_version or body.state not in view["allowed_actions"]:
            raise DomainError("version_conflict", "Отметка изменилась.")
        self.conn.execute(
            """INSERT INTO mentor_feedback_marks VALUES (?,?,?,?,?,?,?,?)""",
            (
                identifier,
                self.project,
                member,
                epoch,
                key,
                body.state,
                view["version"] + 1,
                self.now,
            ),
        )
        record_event(
            self.conn,
            self.project,
            actor,
            "mentor_feedback_marked",
            feedback_id=identifier,
            state=body.state,
        )
        self.changed(row["subject"], row["target"])
        result = next(r for r in rows(self.conn, self.project) if r["id"] == identifier)
        return self.view(result, member, access)

    def changed(self, subject, target):
        self.alerts()
        sync_publish.publish(
            self.conn,
            self.project,
            "team",
            "project_changed",
            None,
            None,
            None,
            str(uuid4()),
            sync_publish.stamp(),
        )
        for person, (_, role, *_) in self.people.items():
            if role == "mentor":
                _, access, _ = self.scope(self.people[person][0])
                # The invalidation itself is confined to the authorized subject.
                if self.includes(person, access, subject, target):
                    sync_publish.publish(
                        self.conn,
                        self.project,
                        sync_publish.personal(person),
                        "review_basis_changed",
                        None,
                        None,
                        None,
                        str(uuid4()),
                        sync_publish.stamp(),
                    )

    def alerts(self):
        delivery = Addressed(self.conn, self.project, "mentor_feedback", self.now, self.people)
        for row in rows(self.conn, self.project) if not self.complete else ():
            if row["state"] == "considered":
                continue
            current, tasks = self.target(row["subject"], row["target"])
            if current != json.loads(row["source"]):
                continue
            for recipient in self.recipients(tasks):
                delivery.send(
                    recipient,
                    "mentor_feedback",
                    "info",
                    [row["id"], row["version"]],
                    task=row["target"] if row["subject"] == "task" else None,
                )
        delivery.finish()


def refresh(conn, project):
    from time import time

    if (
        conn.execute("PRAGMA user_version").fetchone()[0] < 40
        or not conn.execute(
            "SELECT 1 FROM mentor_feedback WHERE project_id=? LIMIT 1", (project,)
        ).fetchone()
    ):
        return
    if not any(role == "teamlead" for _, role, *_ in sync_publish.roster(conn, project).values()):
        return
    Feedback(conn, project, int(time())).alerts()
