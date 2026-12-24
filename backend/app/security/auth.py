"""Users, passwords and login sessions."""

import asyncio
import hashlib
import secrets
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEntry, LoginSession, User, utc_now
from app.db.session import Database
from app.security.permissions import Role

MIN_PASSWORD_LENGTH = 12

_hasher = PasswordHasher()
# Checked when the user name is unknown, so that both failures take equally long.
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _password_matches(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except Argon2Error:
        return False


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"The password needs at least {MIN_PASSWORD_LENGTH} characters.")


def _user_event(user: User, event: str, **details: Any) -> AuditEntry:
    """Made on the command line, so the log cannot say which person did it."""
    return AuditEntry(user_id=user.id, operation="user", event=event, details=details)


class AuthService:
    def __init__(self, database: Database, session_hours: int) -> None:
        self._db = database
        self._lifetime = timedelta(hours=session_hours)
        # Each check takes 64 MiB on purpose, so many logins at once must queue.
        self._hashing = asyncio.Semaphore(4)

    async def create_user(self, username: str, password: str, role: Role = Role.VIEWER) -> User:
        username = username.strip().lower()
        if not username or len(username) > 64:
            raise ValueError("The user name must have 1 to 64 characters.")
        _check_password(password)
        async with self._db.session.begin() as session:
            if await session.scalar(select(User).where(User.username == username)):
                raise ValueError(f"User {username} already exists.")
            user = User(
                username=username, password_hash=_hasher.hash(password), role=role, active=True
            )
            session.add(user)
            await session.flush()
            session.add(_user_event(user, "created", role=role))
        return user

    async def users(self) -> Sequence[User]:
        async with self._db.session() as session:
            return (await session.scalars(select(User).order_by(User.username))).all()

    async def set_role(self, username: str, role: Role) -> None:
        """Takes effect at once: the role is read again with every request."""
        async with self._db.session.begin() as session:
            user = await self._existing(session, username)
            session.add(_user_event(user, "role_changed", old=user.role, new=role))
            user.role = role

    async def set_password(self, username: str, password: str) -> None:
        _check_password(password)
        async with self._db.session.begin() as session:
            user = await self._existing(session, username)
            user.password_hash = _hasher.hash(password)
            await session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
            session.add(_user_event(user, "password_changed"))

    async def set_active(self, username: str, active: bool) -> None:
        async with self._db.session.begin() as session:
            user = await self._existing(session, username)
            user.active = active
            if not active:
                await session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
            session.add(_user_event(user, "enabled" if active else "disabled"))

    @staticmethod
    async def _existing(session: AsyncSession, username: str) -> User:
        user = await session.scalar(select(User).where(User.username == username.strip().lower()))
        if user is None:
            raise ValueError(f"There is no user {username}.")
        return user

    async def record_lockout(self, username: str, address: str | None) -> None:
        name = username.strip().lower()
        async with self._db.session.begin() as session:
            user_id = await session.scalar(select(User.id).where(User.username == name))
            details = {"username": name, "address": address}
            session.add(
                AuditEntry(user_id=user_id or 0, operation="login", event="locked", details=details)
            )

    async def login(
        self, username: str, password: str, address: str | None = None
    ) -> tuple[User, str] | None:
        """The user and a new session token, or None. It does not say which part was wrong."""
        async with self._db.session() as session:
            user = await session.scalar(
                select(User).where(User.username == username.strip().lower())
            )
        password_hash = user.password_hash if user else _DUMMY_HASH
        # In a thread: hashing is slow on purpose and would block every other request.
        async with self._hashing:
            matches = await asyncio.to_thread(_password_matches, password_hash, password)
        if not user or not matches or not user.active:
            return None
        token = secrets.token_urlsafe(32)
        async with self._db.session.begin() as session:
            await session.execute(delete(LoginSession).where(LoginSession.expires_at < utc_now()))
            session.add(
                LoginSession(
                    token_hash=_hash_token(token),
                    user_id=user.id,
                    expires_at=utc_now() + self._lifetime,
                )
            )
            details = {"address": address}
            session.add(
                AuditEntry(user_id=user.id, operation="login", event="succeeded", details=details)
            )
        return user, token

    async def user_for(self, token: str) -> User | None:
        async with self._db.session() as session:
            return (
                await session.scalars(
                    select(User)
                    .join(LoginSession, LoginSession.user_id == User.id)
                    .where(
                        LoginSession.token_hash == _hash_token(token),
                        LoginSession.expires_at > utc_now(),
                        User.active,
                    )
                )
            ).one_or_none()

    async def logout(self, token: str) -> None:
        async with self._db.session.begin() as session:
            await session.execute(
                delete(LoginSession).where(LoginSession.token_hash == _hash_token(token))
            )
