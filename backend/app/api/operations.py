"""Confirm or cancel a proposed change. Only these endpoints can start a change in Odoo."""

from fastapi import APIRouter, HTTPException, status

from app.api.dependencies import ServicesDep, UserDep, too_many
from app.chat.operations import ChangeNotAllowedError, OperationView
from app.security.permissions import changes_allowed

router = APIRouter(prefix="/api/operations", tags=["operations"])


def _found(view: OperationView | None) -> OperationView:
    if view is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This proposal does not exist.")
    return view


@router.post("/{operation_id}/confirm")
async def confirm(operation_id: str, user: UserDep, services: ServicesDep) -> OperationView:
    """Execute it. The answer is its state; a repeated request changes nothing."""
    if seconds := services.usage.decision(user.id):
        raise too_many("Too many confirmations.", seconds)
    try:
        view = await services.operations.confirm(user.id, operation_id, changes_allowed(user.role))
    except ChangeNotAllowedError:
        detail = "Your role does not allow this change. Nothing was changed."
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail) from None
    return _found(view)


@router.post("/{operation_id}/cancel")
async def cancel(operation_id: str, user: UserDep, services: ServicesDep) -> OperationView:
    return _found(await services.operations.cancel(user.id, operation_id))
