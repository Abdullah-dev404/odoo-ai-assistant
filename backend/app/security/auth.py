"""Users, passwords and login sessions."""

import asyncio
import hashlib
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from sqlalchemy import delete, select

from app.db.models import LoginSession, User, utc_now
from app.db.session import Database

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


class AuthService:
    def __init__(self, database: Database, session_hours: int) -> None:
        self._db = database
        self._lifetime = timedelta(hours=session_hours)

    async def create_user(self, username: str, password: str) -> User:
        username = username.strip().lower()
        if not username or len(username) > 64:
            raise ValueError("The user name must have 1 to 64 characters.")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"The password needs at least {MIN_PASSWORD_LENGTH} characters.")
        async with self._db.session.begin() as session:
            if await session.scalar(select(User).where(User.username == username)):
                raise ValueError(f"User {username} already exists.")
            user = User(username=username, password_hash=_hasher.hash(password))
            session.add(user)
        return user

    async def login(self, username: str, password: str) -> tuple[User, str] | None:
        """The user and a new session token, or None. It does not say which part was wrong."""
        async with self._db.session() as session:
            user = await session.scalar(
                select(User).where(User.username == username.strip().lower())
            )
        password_hash = user.password_hash if user else _DUMMY_HASH
        # In a thread: hashing is slow on purpose and would block every other request.
        matches = await asyncio.to_thread(_password_matches, password_hash, password)
        if not user or not matches:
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
                    )
                )
            ).one_or_none()

    async def logout(self, token: str) -> None:
        async with self._db.session.begin() as session:
            await session.execute(
                delete(LoginSession).where(LoginSession.token_hash == _hash_token(token))
            )
