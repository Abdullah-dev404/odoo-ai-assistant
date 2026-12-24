from dataclasses import dataclass, field
from typing import Annotated, cast

from fastapi import Cookie, Depends, HTTPException, Request, status

from app.chat.engine import ChatEngine
from app.chat.history import ChatHistory
from app.chat.operations import OperationDesk
from app.db.models import Conversation, User
from app.security.auth import AuthService
from app.security.limits import LoginGuard, UsageLimits

SESSION_COOKIE = "session"


@dataclass
class Services:
    auth: AuthService
    history: ChatHistory
    engine: ChatEngine
    operations: OperationDesk
    usage: UsageLimits
    logins: LoginGuard = field(default_factory=LoginGuard)
    busy: set[str] = field(default_factory=set)  # conversations being answered right now


def too_many(reason: str, seconds: int) -> HTTPException:
    minutes = -(-seconds // 60)
    when = f"{seconds} seconds" if seconds < 60 else f"{minutes} minute{'s' * (minutes > 1)}"
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        f"{reason} Try again in {when}.",
        headers={"Retry-After": str(seconds)},
    )


def get_services(request: Request) -> Services:
    return cast(Services, request.app.state.services)


ServicesDep = Annotated[Services, Depends(get_services)]
TokenDep = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


async def current_user(services: ServicesDep, token: TokenDep = None) -> User:
    user = await services.auth.user_for(token) if token else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please log in.")
    return user


UserDep = Annotated[User, Depends(current_user)]


async def find_conversation(
    services: ServicesDep, user: UserDep, conversation_id: str
) -> Conversation:
    """404 also for another user's conversation: its existence is not revealed."""
    conversation = await services.history.get(user.id, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This conversation does not exist.")
    return conversation


ConversationDep = Annotated[Conversation, Depends(find_conversation)]
