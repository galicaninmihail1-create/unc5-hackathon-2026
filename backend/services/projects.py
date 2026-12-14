"""Project workflows, referential checks and factual progress calculations."""

from datetime import UTC, datetime
from uuid import uuid4

from backend.api.models import (
    ARTIFACT_MODELS,
    CEREMONY_MODELS,
    ArtifactKind,
    ArtifactWrite,
    CeremonyKind,
    CeremonyWrite,
    ProjectCreate,
    ProjectUpdate,
    SprintCreate,
    TaskAssignmentWrite,
    TaskCreate,
    TaskStatus,
    TaskUpdate,
)
from backend.database.guests import is_guest
from backend.database.lobby import bump_lobby
from backend.database.store import Database, Repository
from backend.services import governance_policy
from backend.services.assignments import assign, assignment_for, assignment_view, assignments
from backend.services.errors import DomainError, not_found


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_record(data: dict, project_id: str | None = None) -> dict:
    timestamp = now()
    record = {**data, "id": str(uuid4()), "created_at": timestamp, "updated_at": timestamp}
    if project_id is not None:
        record["project_id"] = project_id
    return record


def require(repo: Repository, table: str, record_id: str, project_id: str | None = None) -> dict:
    record = repo.get(table, record_id)
    if not record or (project_id is not None and record["project_id"] != project_id):
        raise not_found(
            {"projects": "Проект", "tasks": "Задача", "sprints": "Спринт", "ceremonies": "Встреча"}[
                table
            ]
        )
    return record


def validate_team(project: dict) -> None:
    names = [member["name"] for member in project["team"]]
    if len(names) != len(set(names)):
        raise DomainError(
            "duplicate_member", "Имена участников команды должны быть уникальны.", 422
        )


def validate_assignee(project: dict, assignee: str | None) -> None:
    if assignee and assignee not in {member["name"] for member in project["team"]}:
        raise DomainError("unknown_assignee", "Ответственный отсутствует в команде проекта.", 422)


def require_tasks(repo: Repository, project_id: str, task_ids: list[str]) -> list[dict]:
    records = repo.tasks_by_id(project_id, task_ids)
    if len(records) != len(task_ids):
        raise not_found("Задача")
    return [records[task_id] for task_id in task_ids]


def require_legacy_task(repo: Repository, task_id: str) -> None:
    if repo.connection.execute("SELECT 1 FROM plan_tasks WHERE task_id=?", (task_id,)).fetchone():
        raise DomainError("plan_task_protected", "Задача относится к утверждённому плану.")


def task_statistics(tasks: list[dict]) -> dict:
    counts = {status.value: 0 for status in TaskStatus}
    for task in tasks:
        counts[task["status"]] += 1
    total = len(tasks)
    done = counts[TaskStatus.DONE]
    return {
        "total": total,
        "done": done,
        "unfinished": total - done,
        "completion_percent": round(done / total * 100, 2) if total else None,
        "by_status": counts,
    }


class ProjectService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create_project(
        self, data: ProjectCreate, user_id: str, token: str | None, *, own: bool = False
    ) -> dict:
        from backend.services.auth import unauthenticated, user_for_session

        project = new_record(data.model_dump(mode="json"))
        if own:
            project["project_kind"] = "own"
        validate_team(project)
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            if user_for_session(conn, token).id != user_id:
                raise unauthenticated()
            if is_guest(conn, user_id):
                raise DomainError("registered_account_required", "Создайте аккаунт.", 403)
            repo.save("projects", project)
            repo.connection.execute(
                """INSERT INTO project_memberships (id, project_id, user_id, role)
                   VALUES (?, ?, ?, 'teamlead')""",
                (str(uuid4()), project["id"], user_id),
            )
            return project

    def list_projects(self, user_id: str, offset: int = 0, limit: int = 100) -> list[dict]:
        with self.database.transaction() as repo:
            return repo.project_page(offset, limit, user_id)

    def get_project(self, project_id: str) -> dict:
        with self.database.transaction() as repo:
            return require(repo, "projects", project_id)

    def update_project(
        self,
        project_id: str,
        actor: str,
        token: str | None,
        data: ProjectUpdate,
    ) -> dict:
        with self.database.transaction(write=True) as repo:
            self._require_admin(repo.connection, project_id, actor, token)
            project = require(repo, "projects", project_id)
            previous_name = project["name"]
            project.update(data.model_dump(mode="json", exclude_unset=True))
            validate_team(project)
            if "team" in data.model_fields_set:
                stable = assignments(repo.connection, project_id)
                for task in repo.legacy_tasks(project_id):
                    if task["id"] not in stable:
                        validate_assignee(project, task["assignee"])
            if project["name"] != previous_name:
                bump_lobby(repo.connection, project_id)
            project["updated_at"] = now()
            return repo.save("projects", project)

    def require_admin(self, project_id: str, actor: str, token: str | None) -> None:
        with self.database.transaction() as repo:
            self._require_admin(repo.connection, project_id, actor, token)

    @staticmethod
    def _require_admin(conn, project_id: str, actor: str, token: str | None) -> None:
        from backend.services.auth import unauthenticated, user_for_session

        if user_for_session(conn, token).id != actor:
            raise unauthenticated()
        _, role, _ = governance_policy.identity(conn, project_id, actor)
        authority = governance_policy.explicit(conn, project_id)
        if (authority is not None and authority[0] != actor) or (
            authority is None and role != "teamlead"
        ):
            raise DomainError("forbidden", "Требуются полномочия владельца проекта.", 403)

    def delete_project(self, project_id: str, actor: str, token: str | None) -> None:
        with self.database.transaction(write=True) as repo:
            self._require_admin(repo.connection, project_id, actor, token)
            repo.delete("projects", project_id)

    def get_artifact(self, project_id: str, kind: ArtifactKind) -> dict:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project_id)
            require(repo, "projects", project_id)
            artifact = repo.artifact(project_id, kind)
            if artifact is None:
                raise not_found("Материал")
            return artifact

    def save_artifact(self, project_id: str, kind: ArtifactKind, data: ArtifactWrite) -> dict:
        # Typed validation occurs before opening a write transaction.
        content = ARTIFACT_MODELS[kind].model_validate(data.data).model_dump(mode="json")
        with self.database.transaction(write=True) as repo:
            require(repo, "projects", project_id)
            previous = repo.artifact(project_id, kind)
            version = previous["version"] if previous else 0
            if version != data.expected_version:
                raise DomainError(
                    "version_conflict", "Материал изменился. Загрузите свежую версию."
                )
            if kind == ArtifactKind.STORY_MAP:
                story_ids = {
                    story["id"]
                    for activity in content["activities"]
                    for story in activity["stories"]
                }
                linked_ids = repo.linked_stories(project_id)
                if not linked_ids.issubset(story_ids):
                    raise DomainError(
                        "story_in_use", "Сначала удалите задачи, связанные с удаляемыми историями."
                    )
            return repo.save_artifact(
                {
                    "project_id": project_id,
                    "kind": kind,
                    "data": content,
                    "version": version + 1,
                    "updated_at": now(),
                }
            )

    def create_task(self, project_id: str, data: TaskCreate, actor: str) -> dict:
        with self.database.transaction(write=True) as repo:
            project = require(repo, "projects", project_id)
            validate_assignee(project, data.assignee)
            if data.story_id:
                story_map = repo.artifact(project_id, ArtifactKind.STORY_MAP)
                ids = {
                    story["id"]
                    for activity in (story_map or {}).get("data", {}).get("activities", [])
                    for story in activity["stories"]
                }
                if data.story_id not in ids:
                    raise DomainError("unknown_story", "История не найдена в карте проекта.", 422)
                if repo.story_has_task(project_id, data.story_id):
                    raise DomainError("duplicate_story", "Задача по этой истории уже существует.")
            if data.assignee is not None and data.assignee_membership_id is not None:
                raise DomainError("ambiguous_assignee", "Укажите только один вид назначения.", 422)
            task = new_record(
                data.model_dump(mode="json", exclude={"assignee_membership_id"}), project_id
            )
            task["sprint_id"] = None
            repo.save("tasks", task)
            row = None
            if data.assignee_membership_id is not None:
                row = assign(
                    repo.connection, project_id, actor, task["id"], data.assignee_membership_id, 0
                )
            return assignment_view(task, row)

    def list_tasks(self, project_id: str, status: TaskStatus | None = None) -> list[dict]:
        with self.database.transaction() as repo:
            mentor = governance_policy.mentor_scope(repo.connection, project_id)
            require(repo, "projects", project_id)
            if mentor and not mentor.team:
                return []
            tasks = repo.legacy_tasks(project_id)
            links = assignments(repo.connection, project_id)
            priority = {"critical": 0, "high": 1, "medium": 2, "low": 3}
            return sorted(
                [
                    assignment_view(task, links.get(task["id"]))
                    for task in tasks
                    if status is None or task["status"] == status
                ],
                key=lambda task: (priority[task["priority"]], task["created_at"], task["id"]),
            )

    def update_task(self, project_id: str, task_id: str, data: TaskUpdate) -> dict:
        with self.database.transaction(write=True) as repo:
            project = require(repo, "projects", project_id)
            task = require(repo, "tasks", task_id, project_id)
            require_legacy_task(repo, task_id)
            row = assignment_for(repo.connection, task_id)
            if row is not None and "assignee" in data.model_fields_set:
                raise DomainError(
                    "use_assignment_endpoint", "Измените исполнителя через назначение."
                )
            task.update(data.model_dump(mode="json", exclude_unset=True))
            if row is None:
                validate_assignee(project, task["assignee"])
            if (
                data.status is not None
                and data.status != TaskStatus.DONE
                and task["sprint_id"]
                and repo.sprint_completed(task["sprint_id"])
            ):
                task["sprint_id"] = None
            task["updated_at"] = now()
            repo.save("tasks", task)
            return assignment_view(task, row)

    def set_task_assignment(
        self, project_id: str, task_id: str, actor: str, data: TaskAssignmentWrite
    ) -> dict:
        with self.database.transaction(write=True) as repo:
            task = require(repo, "tasks", task_id, project_id)
            require_legacy_task(repo, task_id)
            governance_policy.require_direct(repo.connection, project_id, actor)
            row = assign(
                repo.connection,
                project_id,
                actor,
                task_id,
                data.assignee_membership_id,
                data.expected_version,
            )
            return assignment_view(task, row)

    def delete_task(self, project_id: str, task_id: str) -> None:
        with self.database.transaction(write=True) as repo:
            require(repo, "tasks", task_id, project_id)
            require_legacy_task(repo, task_id)
            plans = [s for s in repo.list("sprints", project_id) if task_id in s["task_ids"]]
            if any(s["status"] != "planned" for s in plans):
                raise DomainError("task_in_sprint", "Задача входит в историю начатого спринта.")
            if plans:
                raise DomainError("task_in_sprint", "Сначала исключите задачу из плана спринта.")
            repo.delete("tasks", task_id)

    def generate_backlog(self, project_id: str) -> dict:
        """Deterministic, repeatable story-to-task conversion; no invented work."""
        with self.database.transaction(write=True) as repo:
            require(repo, "projects", project_id)
            story_map = repo.artifact(project_id, ArtifactKind.STORY_MAP)
            if not story_map:
                raise DomainError("missing_story_map", "Сначала сохраните User Story Map.")
            known = repo.linked_stories(project_id)
            created = []
            for activity in story_map["data"]["activities"]:
                for story in activity["stories"]:
                    if story["id"] in known:
                        continue
                    task = TaskCreate(
                        title=story["action"],
                        description=(
                            f"Как {story['role']}, хочу {story['action']}, чтобы {story['benefit']}"
                        ),
                        priority=story["priority"],
                        story_id=story["id"],
                        acceptance_criteria=story["acceptance_criteria"],
                    )
                    record = new_record(
                        task.model_dump(mode="json", exclude={"assignee_membership_id"}), project_id
                    )
                    record["sprint_id"] = None
                    repo.save("tasks", record)
                    created.append(assignment_view(record))
            return {"created": created}

    def _validate_sprint_tasks(
        self, repo: Repository, project_id: str, data: SprintCreate, sprint_id: str | None = None
    ) -> list[dict]:
        tasks = require_tasks(repo, project_id, data.task_ids)
        for task in tasks:
            require_legacy_task(repo, task["id"])
            if (
                task["sprint_id"]
                and task["sprint_id"] != sprint_id
                and not repo.sprint_completed(task["sprint_id"])
            ):
                raise DomainError("task_already_planned", "Задача уже включена в другой спринт.")
            if task["status"] == TaskStatus.DONE and (
                sprint_id is None or task["sprint_id"] != sprint_id
            ):
                raise DomainError(
                    "task_already_done", "Выполненная задача не требует нового спринта."
                )
        return tasks

    def _assign_tasks(self, repo: Repository, sprint: dict, tasks: list[dict]) -> None:
        for task in tasks:
            if task["sprint_id"] == sprint["id"]:
                continue
            task["sprint_id"] = sprint["id"]
            task["updated_at"] = now()
            repo.save("tasks", task)

    def create_sprint(self, project_id: str, data: SprintCreate) -> dict:
        with self.database.transaction(write=True) as repo:
            require(repo, "projects", project_id)
            tasks = self._validate_sprint_tasks(repo, project_id, data)
            sprint = new_record(data.model_dump(mode="json"), project_id)
            sprint.update(status="planned", result=None)
            repo.save("sprints", sprint)
            self._assign_tasks(repo, sprint, tasks)
            return sprint

    def list_sprints(self, project_id: str) -> list[dict]:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project_id)
            require(repo, "projects", project_id)
            return repo.list("sprints", project_id)

    def update_sprint(self, project_id: str, sprint_id: str, data: SprintCreate) -> dict:
        with self.database.transaction(write=True) as repo:
            sprint = require(repo, "sprints", sprint_id, project_id)
            if sprint["status"] != "planned":
                raise DomainError("sprint_locked", "Изменять план можно до начала спринта.")
            dates = (data.start_date.isoformat(), data.end_date.isoformat())
            if dates != (sprint["start_date"], sprint["end_date"]) and repo.daily_outside(
                sprint_id, *dates
            ):
                raise DomainError(
                    "daily_outside_plan", "Новые даты спринта исключают сохранённый Daily."
                )
            tasks = self._validate_sprint_tasks(repo, project_id, data, sprint_id)
            removed_ids = sorted(set(sprint["task_ids"]) - set(data.task_ids))
            for task in require_tasks(repo, project_id, removed_ids):
                task.update(sprint_id=None, updated_at=now())
                repo.save("tasks", task)
            sprint.update(data.model_dump(mode="json"), updated_at=now())
            repo.save("sprints", sprint)
            self._assign_tasks(repo, sprint, tasks)
            return sprint

    def transition_sprint(self, project_id: str, sprint_id: str, status: str) -> dict:
        with self.database.transaction(write=True) as repo:
            sprint = require(repo, "sprints", sprint_id, project_id)
            allowed = {"planned": "active", "active": "completed"}
            if allowed.get(sprint["status"]) != status:
                raise DomainError("invalid_transition", "Недопустимый переход состояния спринта.")
            if status == "active":
                if not sprint["task_ids"]:
                    raise DomainError("empty_sprint", "Добавьте задачи перед стартом спринта.")
                if repo.active_sprint_id(project_id):
                    raise DomainError("active_sprint_exists", "В проекте уже есть активный спринт.")
            else:
                tasks = require_tasks(repo, project_id, sprint["task_ids"])
                sprint["result"] = task_statistics(tasks)
                for task in tasks:
                    if task["status"] != TaskStatus.DONE:
                        task.update(sprint_id=None, updated_at=now())
                        repo.save("tasks", task)
            sprint.update(status=status, updated_at=now())
            return repo.save("sprints", sprint)

    def save_ceremony(
        self,
        project_id: str,
        kind: CeremonyKind,
        data: CeremonyWrite,
        ceremony_id: str | None = None,
    ) -> dict:
        content = CEREMONY_MODELS[kind].model_validate(data.data).model_dump(mode="json")
        with self.database.transaction(write=True) as repo:
            project = require(repo, "projects", project_id)
            sprint = require(repo, "sprints", data.sprint_id, project_id)
            if kind == CeremonyKind.DAILY and not (
                sprint["start_date"] <= data.occurred_on.isoformat() <= sprint["end_date"]
            ):
                raise DomainError(
                    "outside_sprint", "Дата встречи должна входить в даты спринта.", 422
                )
            if kind == CeremonyKind.DAILY:
                validate_assignee(project, content["member"])
            if ceremony_id:
                record = require(repo, "ceremonies", ceremony_id, project_id)
                if record["kind"] != kind:
                    raise not_found("Встреча")
            else:
                record = new_record({}, project_id)
                record.pop("updated_at")
            record.update(data.model_dump(mode="json"), kind=kind, data=content)
            return repo.save("ceremonies", record)

    def list_ceremonies(self, project_id: str, kind: CeremonyKind) -> list[dict]:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project_id)
            require(repo, "projects", project_id)
            return [r for r in repo.list("ceremonies", project_id) if r["kind"] == kind]

    @staticmethod
    def _progress(
        project_id: str,
        tasks: list[dict],
        active_id: str | None,
        dailies: list[dict],
        saved_kinds: set[str],
    ) -> dict:
        current = None
        if active_id:
            current = {
                **task_statistics([t for t in tasks if t["sprint_id"] == active_id]),
                "sprint_id": active_id,
            }
        # Latest Daily per participant of the active sprint replaces previous blockers.
        latest = {}
        for report in sorted(dailies, key=lambda r: (r["occurred_on"], r["created_at"])):
            latest[report["data"]["member"]] = report["data"]["blockers"]
        artifacts = [kind for kind in ArtifactKind if kind in saved_kinds]
        missing = []
        if not tasks:
            missing.append("Нет задач для расчёта процента выполнения.")
        if not active_id:
            missing.append("Нет активного спринта.")
        return {
            **task_statistics(tasks),
            "project_id": project_id,
            "current_sprint": current,
            "blockers": list(dict.fromkeys(b for blockers in latest.values() for b in blockers)),
            "saved_artifacts": artifacts,
            "missing_data": missing,
        }

    def progress(self, project_id: str) -> dict:
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project_id)
            require(repo, "projects", project_id)
            active_id = repo.active_sprint_id(project_id)
            return self._progress(
                project_id,
                repo.task_states(project_id),
                active_id,
                repo.sprint_dailies(active_id) if active_id else [],
                repo.saved_kinds(project_id),
            )

    def context(self, project_id: str) -> dict:
        """A consistent project snapshot for the AI module, without configuration/secrets."""
        with self.database.transaction() as repo:
            governance_policy.require_team_view(repo.connection, project_id)
            project = require(repo, "projects", project_id)
            artifacts = repo.artifacts(project_id)
            tasks = repo.legacy_tasks(project_id)
            sprints = repo.list("sprints", project_id)
            ceremonies = repo.list("ceremonies", project_id)
            active_id = next((s["id"] for s in sprints if s["status"] == "active"), None)
            dailies = [
                r for r in ceremonies if r["sprint_id"] == active_id and r["kind"] == "daily"
            ]
            return {
                "project": project,
                "artifacts": {kind: record["data"] for kind, record in artifacts.items()},
                "artifact_versions": {
                    kind: record["version"] for kind, record in artifacts.items()
                },
                "tasks": tasks,
                "sprints": sprints,
                "ceremonies": ceremonies,
                "progress": self._progress(project_id, tasks, active_id, dailies, set(artifacts)),
            }
