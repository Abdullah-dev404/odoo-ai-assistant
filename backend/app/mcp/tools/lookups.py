"""Tools that find what a new invoice or entry refers to."""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_read_tool
from app.mcp.tools.parameters import CompanyId, Limit
from app.schemas.operations import PartnerList, TaxList
from app.services.lookup_service import LookupService
from app.services.odoo_client import OdooClient


def register(server: MCPServer[Any], odoo: OdooClient) -> None:
    service = LookupService(odoo)

    async def find_partners(
        search: Annotated[str, Field(min_length=2, max_length=100, description="Part of a name.")],
        company_id: CompanyId = None,
        limit: Limit = 20,
    ) -> PartnerList:
        """Customers, vendors and other contacts by name. For balances use the balance tools."""
        return await service.find_partners(search=search, company_id=company_id, limit=limit)

    async def get_taxes(
        use: Annotated[
            Literal["sale", "purchase"] | None,
            Field(description="sale for customer invoices, purchase for vendor bills."),
        ] = None,
        company_id: CompanyId = None,
    ) -> TaxList:
        """The taxes that can be put on invoice and bill lines."""
        return await service.get_taxes(use=use, company_id=company_id)

    add_read_tool(server, "Contacts", find_partners)
    add_read_tool(server, "Taxes", get_taxes)
