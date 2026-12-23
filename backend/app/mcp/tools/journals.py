"""Journal entry tools."""

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_read_tool
from app.mcp.tools.parameters import (
    CompanyId,
    DateFrom,
    DateTo,
    JournalId,
    Limit,
    Number,
    RecordId,
)
from app.schemas.accounting import JournalEntry, JournalEntryList
from app.services.journal_service import JournalService
from app.services.odoo_client import OdooClient

Search = Annotated[
    str | None,
    Field(min_length=1, max_length=100, description="Part of the number, reference or partner."),
]


def register(server: MCPServer[Any], odoo: OdooClient) -> None:
    service = JournalService(odoo)

    async def get_journal_entries(
        date_from: DateFrom = None,
        date_to: DateTo = None,
        journal_id: JournalId = None,
        search: Search = None,
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> JournalEntryList:
        """Posted journal entries by ACCOUNTING date, newest first, invoices included.

        For drafts use get_unposted_journal_entries.
        """
        return await service.get_journal_entries(
            date_from=date_from,
            date_to=date_to,
            journal_id=journal_id,
            search=search,
            company_id=company_id,
            limit=limit,
        )

    async def get_unposted_journal_entries(
        date_from: DateFrom = None,
        date_to: DateTo = None,
        journal_id: JournalId = None,
        search: Search = None,
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> JournalEntryList:
        """Draft journal entries, invoices and bills that are not posted yet."""
        return await service.get_journal_entries(
            date_from=date_from,
            date_to=date_to,
            journal_id=journal_id,
            search=search,
            company_id=company_id,
            limit=limit,
            entry_states=("draft",),
        )

    async def get_journal_entry(
        entry_id: RecordId = None, number: Number = None, company_id: CompanyId = None
    ) -> JournalEntry:
        """One journal entry with all its debit and credit lines."""
        return await service.get_journal_entry(
            entry_id=entry_id, number=number, company_id=company_id
        )

    add_read_tool(server, "Journal entries", get_journal_entries)
    add_read_tool(server, "Unposted journal entries", get_unposted_journal_entries)
    add_read_tool(server, "Journal entry", get_journal_entry)
