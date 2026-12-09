"""Accounts, revocable sessions and persistent request limits."""

import re
import secrets
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256
from sqlite3 import Connection
from threading import BoundedSemaphore
from time import time
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from backend.database.store import Database
from backend.services.errors import DomainError

SESSION_SECONDS = 12 * 60 * 60
ATTEMPT_WINDOW = 600
TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")


class ProjectRole(StrEnum):
    TEAMLEAD = "teamlead"
    MEMBER = "member"
    MENTOR = "mentor"


@dataclass(frozen=True)
class User:
    id: str
    username: str
    display_name: str


@dataclass(frozen=True)
class Session:
    user: User
    token: str = field(repr=False)


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def unauthenticated() -> DomainError:
    return DomainError("authentication_required", "Войдите в аккаунт.", 401)


def forbidden() -> DomainError:
    return DomainError("forbidden", "Недостаточно прав для этой операции.", 403)


class AuthService:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
        self.dummy_hash = self.hasher.hash(secrets.token_urlsafe(32))
        self.hash_slots = BoundedSemaphore(4)

    def _reserve_attempt(self, *limits: tuple[str, int]) -> None:
        now = int(time())
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            conn.execute("DELETE FROM auth_attempts WHERE expires_at <= ?", (now,))
            for scope, limit in limits:
                bucket = _digest(scope)
                row = conn.execute(
                    "SELECT attempts FROM auth_attempts WHERE bucket = ?", (bucket,)
                ).fetchone()
                if row and row[0] >= limit:
                    raise DomainError(
                        "auth_rate_limited",
                        "Слишком много попыток. Повторите позже.",
                        429,
                        retry_after=ATTEMPT_WINDOW,
                    )
                conn.execute(
                    """INSERT INTO auth_attempts VALUES (?, 1, ?)
                       ON CONFLICT(bucket) DO UPDATE SET attempts = attempts + 1""",
                    (bucket, now + ATTEMPT_WINDOW),
                )

    def _new_session(self, conn: Connection, user: User, previous: str | None) -> Session:
        now = int(time())
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        if previous and TOKEN_FORMAT.fullmatch(previous):
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_digest(previous),))
        token = secrets.token_urlsafe(32)
        conn.execute(
            "INSERT INTO sessions (id, user_id, token_hash, expires_at) VALUES (?, ?, ?, ?)",
            (str(uuid4()), user.id, _digest(token), now + SESSION_SECONDS),
        )
        return Session(user, token)

    def register(
        self, username: str, display_name: str, password: str, ip: str, previous: str | None
    ) -> Session:
        self._reserve_attempt((f"register:ip:{ip}", 20))
        with self.hash_slots:
            password_hash = self.hasher.hash(password)
        user = User(str(uuid4()), username, display_name)
        with self.database.transaction(write=True) as repo:
            conn = repo.connection
            created = conn.execute(
                """INSERT INTO users (id, username, display_name, password_hash)
                   VALUES (?, ?, ?, ?) ON CONFLICT(username) DO NOTHING""",
                (user.id, username, display_name, password_hash),
            )
            if not created.rowcount:
                raise DomainError("username_taken", "Это имя пользователя уже занято.")
            return self._new_session(conn, user, previous)

    def login(self, username: str, password: str, ip: str, previous: str | None) -> Session:
        self._reserve_attempt((f"login:ip:{ip}", 30), (f"login:account:{username}", 5))
        with self.database.transaction() as repo:
            row = repo.connection.execute(
                "SELECT id, username, display_name, password_hash FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        with self.hash_slots:
            try:
                self.hasher.verify(row[3] if row else self.dummy_hash, password)
            except VerificationError:
                row = None
        if row is None:
            raise DomainError("invalid_credentials", "Неверное имя пользователя или пароль.", 401)
        with self.database.transaction(write=True) as repo:
            return self._new_session(repo.connection, User(*row[:3]), previous)

    def current_user(self, token: str | None) -> User:
        if not token or not TOKEN_FORMAT.fullmatch(token):
            raise unauthenticated()
        with self.database.transaction() as repo:
            row = repo.connection.execute(
                """SELECT u.id, u.username, u.display_name
                   FROM sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash = ? AND s.expires_at > ?""",
                (_digest(token), int(time())),
            ).fetchone()
        if row is None:
            raise unauthenticated()
        return User(*row)

    def logout(self, token: str | None) -> None:
        if token and TOKEN_FORMAT.fullmatch(token):
            with self.database.transaction(write=True) as repo:
                repo.connection.execute(
                    "DELETE FROM sessions WHERE token_hash = ?", (_digest(token),)
                )

    def project_role(self, user_id: str, project_id: str) -> ProjectRole:
        with self.database.transaction() as repo:
            row = repo.connection.execute(
                """SELECT role FROM project_memberships WHERE project_id = ? AND user_id = ?
                   AND EXISTS (SELECT 1 FROM project_memberships
                               WHERE project_id = ? AND role = 'teamlead')""",
                (project_id, user_id, project_id),
            ).fetchone()
        if row is None:
            raise DomainError("not_found", "Не удалось найти ресурс «Проект».", 404)
        return ProjectRole(row[0])
