"""Saved conversations. Every query is limited to the user who owns the conversation."""

from collections.abc import Sequence

from sqlalchemy import delete, func, select

from app.ai.messages import Message, UserMessage, message_adapter
from app.db.models import AuditEntry, Conversation, Operation, StoredMessage, utc_now
from app.db.session import Database
from app.schemas.operations import PreparedOperation

TITLE_LENGTH = 60


def _title(question: str) -> str:
    line = " ".join(question.split())
    return line if len(line) <= TITLE_LENGTH else line[: TITLE_LENGTH - 1].rstrip() + "…"


class ChatHistory:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def conversations(self, user_id: int) -> Sequence[Conversation]:
        async with self._db.session() as session:
            return (
                await session.scalars(
                    select(Conversation)
                    .where(Conversation.user_id == user_id)
                    .order_by(Conversation.updated_at.desc())
                )
            ).all()

    async def get(self, user_id: int, conversation_id: str) -> Conversation | None:
        async with self._db.session() as session:
            return (
                await session.scalars(
                    select(Conversation).where(
                        Conversation.id == conversation_id, Conversation.user_id == user_id
                    )
                )
            ).one_or_none()

    async def messages(self, conversation: Conversation) -> list[Message]:
        async with self._db.session() as session:
            rows = await session.scalars(
                select(StoredMessage.payload)
                .where(StoredMessage.conversation_id == conversation.id)
                .order_by(StoredMessage.position)
            )
            return [message_adapter.validate_python(payload) for payload in rows]

    async def save_turn(
        self,
        user_id: int,
        conversation: Conversation | None,
        messages: Sequence[Message],
        proposals: Sequence[PreparedOperation] = (),
    ) -> Conversation:
        """Add one complete turn, all of it or nothing. Starts a conversation if there is none."""
        async with self._db.session.begin() as session:
            if conversation is None:
                question = next(m.text for m in messages if isinstance(m, UserMessage))
                conversation = Conversation(user_id=user_id, title=_title(question))
                session.add(conversation)
                await session.flush()
                start = 0
            else:
                conversation = await session.merge(conversation)
                conversation.updated_at = utc_now()
                last = await session.scalar(
                    select(func.max(StoredMessage.position)).where(
                        StoredMessage.conversation_id == conversation.id
                    )
                )
                start = 0 if last is None else last + 1
            session.add_all(
                StoredMessage(
                    conversation_id=conversation.id,
                    position=start + n,
                    payload=message.model_dump(mode="json"),
                )
                for n, message in enumerate(messages)
            )
            for prepared in proposals:
                proposal = prepared.proposal.model_dump(mode="json")
                session.add(
                    Operation(
                        id=prepared.proposal_id,
                        user_id=user_id,
                        conversation_id=conversation.id,
                        name=prepared.operation,
                        proposal=proposal,
                        seal=prepared.seal,
                        expires_at=prepared.expires_at,
                    )
                )
                session.add(
                    AuditEntry(
                        user_id=user_id,
                        operation_id=prepared.proposal_id,
                        operation=prepared.operation,
                        event="prepared",
                        details={"conversation_id": conversation.id, "proposal": proposal},
                    )
                )
        return conversation

    async def delete(self, conversation: Conversation) -> None:
        async with self._db.session.begin() as session:
            await session.execute(
                delete(StoredMessage).where(StoredMessage.conversation_id == conversation.id)
            )
            await session.execute(delete(Conversation).where(Conversation.id == conversation.id))
