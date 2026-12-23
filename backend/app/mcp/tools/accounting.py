"""Accounting query tools."""

from datetime import date
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_read_tool
from app.schemas.accounting import AccountBalance, AccountType, ChartOfAccounts
from app.services.accounting_service import AccountingService

CompanyId = Annotated[
    int | None,
    Field(gt=0, description="Needed only when the user has access to several companies."),
]


def register(server: MCPServer[Any], service: AccountingService) -> None:
    async def get_chart_of_accounts(
        search: Annotated[
            str | None,
            Field(min_length=1, max_length=100, description="Start of the code, or part of name."),
        ] = None,
        account_type: AccountType | None = None,
        company_id: CompanyId = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 200,
    ) -> ChartOfAccounts:
        """List accounts with their ID, code, name and type. It holds no balances.

        Use it to find the account the user means. If several match, ask the user which one.
        If `truncated` is true, say so and narrow the search.
        """
        return await service.get_chart_of_accounts(
            company_id=company_id, search=search, account_type=account_type, limit=limit
        )

    async def get_account_balance(
        account_id: Annotated[int | None, Field(gt=0)] = None,
        account_code: Annotated[str | None, Field(min_length=1, max_length=64)] = None,
        date_from: Annotated[
            date | None, Field(description="First accounting date. Default: fiscal year start.")
        ] = None,
        date_to: Annotated[
            date | None, Field(description="Last accounting date, included. Default: today.")
        ] = None,
        company_id: CompanyId = None,
        include_draft: Annotated[
            bool, Field(description="Also count draft entries. Only when the user asks for it.")
        ] = False,
    ) -> AccountBalance:
        """Opening balance, total debits, total credits and closing balance of ONE account.

        Give either account_id or account_code, taken from get_chart_of_accounts. Report the
        amounts exactly as returned, with the company, currency, dates and posted/draft scope.
        """
        return await service.get_account_balance(
            account_id=account_id,
            account_code=account_code,
            date_from=date_from,
            date_to=date_to,
            company_id=company_id,
            include_draft=include_draft,
        )

    add_read_tool(server, "Chart of accounts", get_chart_of_accounts)
    add_read_tool(server, "Account balance", get_account_balance)
