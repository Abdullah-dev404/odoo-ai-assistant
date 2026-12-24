"""The user's decision about a proposed change, and its execution.

A proposal moves from `pending` to `executing` in one atomic step, so two clicks, two tabs or a
repeated request can never run it twice. Every step is written to the audit log.
"""

import asyncio
import logging
import re
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel
from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat.engine import Connect
from app.db.models import AuditEntry, Conversation, Operation, utc_now
from app.db.session import Database

logger = logging.getLogger(__name__)

EXECUTE_TOOL = "execute_confirmed_operation"
SUMMARY_LIMIT = 20
UNKNOWN = (
    "It is not certain whether this was done. Check in Odoo before you try again, so that it is "
    "not done twice."
)
NOT_REACHED = "The accounting service cannot be reached. Nothing was changed. Ask for it again."

Status = Literal["pending", "expired", "cancelled", "executing", "done", "failed", "unknown"]


class ChangeNotAllowedError(Exception):
    pass


class OperationView(BaseModel):
    id: str
    status: Status
    expires_at: datetime
    result: dict[str, Any] | None
    error: str | None


def _status(row: Operation) -> Status:
    if row.status == "pending" and row.expires_at <= utc_now():
        return "expired"
    return cast(Status, row.status)


def _view(row: Operation) -> OperationView:
    return OperationView(
        id=row.id,
        status=_status(row),
        expires_at=row.expires_at,
        result=row.result,
        error=row.error,
    )


def _audit(row: Operation, event: str, details: dict[str, Any] | None = None) -> AuditEntry:
    return AuditEntry(
        user_id=row.user_id,
        operation_id=row.id,
        operation=row.name,
        event=event,
        details=details or {},
    )


class OperationDesk:
    def __init__(self, database: Database, connect: Connect) -> None:
        self._db = database
        self._connect = connect
        self._running: set[asyncio.Task[OperationView]] = set()

    async def recover(self) -> None:
        """At startup: nobody is waiting any more for what was running when the server stopped."""
        async with self._db.session.begin() as session:
            for row in await session.scalars(
                select(Operation).where(Operation.status == "executing")
            ):
                row.status, row.error = "unknown", UNKNOWN
                session.add(_audit(row, "unknown", {"error": "The server stopped meanwhile."}))

    async def finish_running(self) -> None:
        await asyncio.gather(*self._running, return_exceptions=True)

    async def in_conversation(self, conversation: Conversation) -> list[OperationView]:
        return [_view(row) for row in await self._rows(conversation)]

    async def summary(self, conversation: Conversation) -> list[dict[str, Any]]:
        """For the AI: what became of its proposals."""
        return [
            {
                "proposal_id": row.id,
                "title": row.proposal["title"],
                "status": _status(row),
                "result": row.result,
                "error": row.error,
            }
            for row in (await self._rows(conversation))[-SUMMARY_LIMIT:]
        ]

    async def _rows(self, conversation: Conversation) -> Sequence[Operation]:
        async with self._db.session() as session:
            return (
                await session.scalars(
                    select(Operation)
                    .where(
                        Operation.conversation_id == conversation.id,
                        Operation.user_id == conversation.user_id,
                    )
                    .order_by(Operation.created_at, Operation.id)
                )
            ).all()

    async def cancel_pending(self, conversation: Conversation) -> None:
        for row in await self._rows(conversation):
            if row.status == "pending":
                await self.cancel(row.user_id, row.id)

    async def cancel(self, user_id: int, operation_id: str) -> OperationView | None:
        """None if this user has no such proposal. Otherwise its state, changed or not."""
        async with self._db.session.begin() as session:
            row, taken = await self._take(session, user_id, operation_id, "cancelled")
            if row and taken:
                session.add(_audit(row, "cancelled"))
            return _view(row) if row else None

    async def confirm(
        self, user_id: int, operation_id: str, allowed_changes: Collection[str]
    ) -> OperationView | None:
        """Raises ChangeNotAllowedError if the user's role has changed since it was prepared."""
        async with self._db.session.begin() as session:
            mine = (Operation.id == operation_id, Operation.user_id == user_id)
            found = (await session.scalars(select(Operation).where(*mine))).one_or_none()
            denied = found is not None and found.name not in allowed_changes
            if found and denied:
                session.add(_audit(found, "denied"))
        if denied:
            raise ChangeNotAllowedError
        async with self._db.session.begin() as session:
            row, taken = await self._take(session, user_id, operation_id, "executing")
            if row is None:
                return None
            if not taken:
                return _view(row)
            session.add(_audit(row, "confirmed"))
        # A task of its own, so that closing the browser does not interrupt it halfway.
        task = asyncio.create_task(self._execute(row))
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return await asyncio.shield(task)

    @staticmethod
    async def _take(
        session: AsyncSession, user_id: int, operation_id: str, status: str
    ) -> tuple[Operation | None, bool]:
        mine = (Operation.id == operation_id, Operation.user_id == user_id)
        changed = await session.execute(
            update(Operation)
            .where(*mine, Operation.status == "pending", Operation.expires_at > utc_now())
            .values(status=status)
            .execution_options(synchronize_session=False)
        )
        row = (await session.scalars(select(Operation).where(*mine))).one_or_none()
        return row, cast(CursorResult[Any], changed).rowcount == 1

    async def _execute(self, row: Operation) -> OperationView:
        status, result, error = await self._call(row.seal)
        async with self._db.session.begin() as session:
            row = await session.merge(row)
            row.status, row.result, row.error = status, result, error
            session.add(_audit(row, status, result or {"error": error}))
        logger.info("Operation %s (%s): %s", row.id, row.name, status)
        return _view(row)

    async def _call(self, seal: str) -> tuple[Status, dict[str, Any] | None, str | None]:
        sent = False
        try:
            async with self._connect() as client:
                sent = True
                answer = await client.call_tool(EXECUTE_TOOL, {"seal": seal})
                if not answer.is_error:
                    return "done", answer.structured_content, None
                text = " ".join(getattr(block, "text", "") for block in answer.content)
        except Exception:
            logger.exception("Executing a confirmed operation failed")
            return ("unknown", None, UNKNOWN) if sent else ("failed", None, NOT_REACHED)
        # Only our own coded errors say for certain that nothing was changed.
        match = re.search(r"\[(\w+)\] (.+)", text, re.DOTALL)
        if match is None or match[1] == "unknown_outcome":
            return "unknown", None, UNKNOWN
        return "failed", None, match[2]
