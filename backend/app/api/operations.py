"""Confirm or cancel a proposed change. Only these endpoints can start a change in Odoo."""

from fastapi import APIRouter, HTTPException, status

from app.api.dependencies import ServicesDep, UserDep
from app.chat.operations import OperationView

router = APIRouter(prefix="/api/operations", tags=["operations"])


def _found(view: OperationView | None) -> OperationView:
    if view is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This proposal does not exist.")
    return view


@router.post("/{operation_id}/confirm")
async def confirm(operation_id: str, user: UserDep, services: ServicesDep) -> OperationView:
    """Execute it. The answer is its state; a repeated request changes nothing."""
    return _found(await services.operations.confirm(user.id, operation_id))


@router.post("/{operation_id}/cancel")
async def cancel(operation_id: str, user: UserDep, services: ServicesDep) -> OperationView:
    return _found(await services.operations.cancel(user.id, operation_id))
