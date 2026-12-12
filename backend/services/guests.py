"""Invitation entry, proof of guest ownership and in-place account registration."""

import secrets
from sqlite3 import Connection
from time import time
from uuid import uuid4

from backend.services.account_lifecycle import erase
from backend.services.auth import TOKEN_FORMAT, AuthService, User, _digest, user_for_session
from backend.services.errors import DomainError
from backend.services.memberships import redeem_invitation


def _check_secret(secret: str) -> str:
    if not TOKEN_FORMAT.fullmatch(secret):
        raise DomainError("guest_recovery_unavailable", "Восстановление гостя недоступно.", 404)
    return _digest(secret)


def _for_secret(conn: Connection, digest: str) -> User:
    row = conn.execute(
        """SELECT u.id,u.username,u.display_name FROM guest_identities g
           JOIN users u ON u.id=g.user_id WHERE g.recovery_hash=?""",
        (digest,),
    ).fetchone()
    if row is None:
        raise DomainError("guest_recovery_unavailable", "Восстановление гостя недоступно.", 404)
    return User(*row)


def _prove(conn: Connection, actor: str, cookie: str | None, digest: str) -> User:
    user = user_for_session(conn, cookie)
    if user.id != actor or _for_secret(conn, digest).id != actor:
        raise DomainError("guest_recovery_unavailable", "Восстановление гостя недоступно.", 404)
    return user


def _require_new_identity(conn: Connection, cookie: str | None) -> None:
    try:
        user_for_session(conn, cookie)
    except DomainError:
        return
    raise DomainError("identity_already_authenticated", "Используйте текущую сессию.")


def join(auth: AuthService, invitation: str, name: str, ip: str, cookie: str | None):
    auth._reserve_attempt((f"guest-join:ip:{ip}", 20))
    actor = str(uuid4())
    user = User(actor, "!guest:" + actor, name)
    recovery = secrets.token_urlsafe(32)
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        _require_new_identity(conn, cookie)
        conn.execute(
            "INSERT INTO users (id,username,display_name,password_hash) VALUES (?,?,?,'')",
            (actor, user.username, name),
        )
        conn.execute(
            "INSERT INTO guest_identities VALUES (?,?,?)", (actor, _digest(recovery), int(time()))
        )
        membership = redeem_invitation(conn, actor, invitation)
        return auth._new_session(conn, user, cookie), recovery, membership


def recover(auth: AuthService, secret: str, ip: str, cookie: str | None):
    digest = _check_secret(secret)
    auth._reserve_attempt((f"guest-recover:ip:{ip}", 30))
    recovery = secrets.token_urlsafe(32)
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        user = _for_secret(conn, digest)
        if cookie:
            try:
                current = user_for_session(conn, cookie)
            except DomainError:
                current = None
            if current is not None and current.id != user.id:
                raise DomainError("identity_already_authenticated", "Используйте текущую сессию.")
        conn.execute(
            "UPDATE guest_identities SET recovery_hash=? WHERE user_id=?",
            (_digest(recovery), user.id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user.id,))
        return auth._new_session(conn, user, None), recovery


def register(
    auth: AuthService,
    actor: str,
    cookie: str | None,
    secret: str,
    username: str,
    password: str,
):
    digest = _check_secret(secret)
    auth._reserve_attempt((f"guest-register:{actor}", 5))
    with auth.hash_slots:
        password_hash = auth.hasher.hash(password)
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        guest = _prove(conn, actor, cookie, digest)
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise DomainError("username_taken", "Это имя пользователя уже занято.")
        conn.execute(
            "UPDATE users SET username=?,password_hash=? WHERE id=?",
            (username, password_hash, actor),
        )
        conn.execute("DELETE FROM guest_identities WHERE user_id=?", (actor,))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (actor,))
        return auth._new_session(conn, User(actor, username, guest.display_name), None)


def revoke(auth: AuthService, actor: str, cookie: str | None, secret: str, delete: bool) -> None:
    digest = _check_secret(secret)
    with auth.database.transaction(write=True) as repo:
        conn = repo.connection
        _prove(conn, actor, cookie, digest)
        if delete:
            erase(repo, actor, int(time()))
        else:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (actor,))
