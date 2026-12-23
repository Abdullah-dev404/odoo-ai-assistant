"""Reconciliation tools."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_read_tool
from app.mcp.tools.parameters import (
    AccountCode,
    AccountId,
    CompanyId,
    Limit,
    Number,
    PartnerName,
    RecordId,
)
from app.schemas.documents import OpenItemList, ReconciliationStatus
from app.services.odoo_client import OdooClient
from app.services.reconciliation_service import ReconciliationService

Source = Annotated[
    Literal["ledger", "bank_statement"],
    Field(
        description="ledger: open items on receivable, payable and other matching accounts. "
        "bank_statement: bank lines not yet matched with an invoice, payment or account."
    ),
]


def register(server: MCPServer[Any], odoo: OdooClient) -> None:
    service = ReconciliationService(odoo)

    async def get_unreconciled_transactions(
        source: Source = "ledger",
        account_id: AccountId = None,
        account_code: AccountCode = None,
        partner_name: PartnerName = None,
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> OpenItemList:
        """Posted transactions that are not fully matched yet, oldest first."""
        return await service.get_unreconciled(
            source=source,
            account_id=account_id,
            account_code=account_code,
            partner_name=partner_name,
            company_id=company_id,
            limit=limit,
        )

    async def get_reconciliation_status(
        entry_id: RecordId = None, number: Number = None, company_id: CompanyId = None
    ) -> ReconciliationStatus:
        """Whether an entry, invoice or payment is matched, and with which entries."""
        return await service.get_reconciliation_status(
            entry_id=entry_id, number=number, company_id=company_id
        )

    add_read_tool(server, "Unreconciled transactions", get_unreconciled_transactions)
    add_read_tool(server, "Reconciliation status", get_reconciliation_status)
