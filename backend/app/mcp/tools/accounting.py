"""Accounting query tools."""

from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_read_tool
from app.mcp.tools.parameters import (
    AccountCode,
    AccountId,
    AsOf,
    CompanyId,
    IncludeDraft,
    JournalId,
    Limit,
    PeriodEnd,
    PeriodStart,
)
from app.schemas.accounting import (
    AccountBalance,
    AccountingContext,
    AccountTransactions,
    AccountType,
    BalanceSheet,
    ChartOfAccounts,
    GeneralLedger,
    LiquidityBalance,
    MovementSummary,
    PartnerBalances,
    ProfitAndLoss,
    TrialBalance,
)
from app.services.accounting_service import AccountingService, GroupBy
from app.services.journal_service import JournalService
from app.services.odoo_client import OdooClient
from app.services.report_service import ReportService


def register(server: MCPServer[Any], odoo: OdooClient) -> None:
    accounting = AccountingService(odoo)
    reports = ReportService(odoo)
    journals = JournalService(odoo)

    async def get_accounting_context() -> AccountingContext:
        """Today's date in Odoo, the companies, their currency and current fiscal year."""
        return await accounting.get_context()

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
        return await accounting.get_chart_of_accounts(
            company_id=company_id, search=search, account_type=account_type, limit=limit
        )

    async def get_account_balance(
        account_id: AccountId = None,
        account_code: AccountCode = None,
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
    ) -> AccountBalance:
        """Opening balance, total debits, total credits and closing balance of ONE account.

        Give either account_id or account_code, taken from get_chart_of_accounts. Report the
        amounts exactly as returned, with the company, currency, dates and posted/draft scope.
        """
        return await accounting.get_account_balance(
            account_id=account_id,
            account_code=account_code,
            date_from=date_from,
            date_to=date_to,
            company_id=company_id,
            include_draft=include_draft,
        )

    async def get_debit_credit_summary(
        group_by: GroupBy = "account",
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        journal_id: JournalId = None,
        account_id: AccountId = None,
        account_code: AccountCode = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
        limit: Limit = 100,
    ) -> MovementSummary:
        """Total debits and credits WITHIN a period, by account, type, journal or partner.

        These are movements, not balances. For opening and closing balances of all accounts use
        get_trial_balance; for one account use get_account_balance.
        """
        return await accounting.get_movements(
            group_by=group_by,
            date_from=date_from,
            date_to=date_to,
            journal_id=journal_id,
            account_id=account_id,
            account_code=account_code,
            company_id=company_id,
            include_draft=include_draft,
            limit=limit,
        )

    async def get_expense_summary(
        group_by: GroupBy = "account",
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
        limit: Limit = 100,
    ) -> MovementSummary:
        """Expenses of a period, largest first. `net_movement` is the total expense.

        Covers operating expenses, cost of revenue, depreciation and other expenses.
        """
        return await accounting.get_movements(
            group_by=group_by,
            date_from=date_from,
            date_to=date_to,
            company_id=company_id,
            include_draft=include_draft,
            limit=limit,
            expenses_only=True,
        )

    async def get_trial_balance(
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
    ) -> TrialBalance:
        """Opening balance, debit, credit and closing balance of every account.

        If `is_balanced` is false, warn the user clearly before showing anything else.
        """
        return await reports.get_trial_balance(
            date_from=date_from, date_to=date_to, company_id=company_id, include_draft=include_draft
        )

    async def get_profit_and_loss(
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
    ) -> ProfitAndLoss:
        """Profit and loss (income) statement for a period, on an accrual basis."""
        return await reports.get_profit_and_loss(
            date_from=date_from, date_to=date_to, company_id=company_id, include_draft=include_draft
        )

    async def get_balance_sheet(
        date_to: AsOf = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
    ) -> BalanceSheet:
        """Assets, liabilities and equity on a given day.

        If `is_balanced` is false, warn the user clearly before showing anything else.
        """
        return await reports.get_balance_sheet(
            date_to=date_to, company_id=company_id, include_draft=include_draft
        )

    async def get_cash_balance(
        date_to: AsOf = None, company_id: CompanyId = None, include_draft: IncludeDraft = False
    ) -> LiquidityBalance:
        """Balance of the cash accounts on a given day. Bank accounts: get_bank_balance."""
        return await accounting.get_liquidity(
            kind="cash", date_to=date_to, company_id=company_id, include_draft=include_draft
        )

    async def get_bank_balance(
        date_to: AsOf = None, company_id: CompanyId = None, include_draft: IncludeDraft = False
    ) -> LiquidityBalance:
        """Book balance of the bank accounts on a given day. Credit cards are not included."""
        return await accounting.get_liquidity(
            kind="bank", date_to=date_to, company_id=company_id, include_draft=include_draft
        )

    async def get_customer_balances(
        date_to: AsOf = None, company_id: CompanyId = None, limit: Limit = 50
    ) -> PartnerBalances:
        """How much customers owe us, in total and per customer (accounts receivable).

        Prefer this to adding up invoices: it also counts credit notes and advance payments.
        """
        return await accounting.get_partner_balances(
            kind="receivable", date_to=date_to, company_id=company_id, limit=limit
        )

    async def get_vendor_balances(
        date_to: AsOf = None, company_id: CompanyId = None, limit: Limit = 50
    ) -> PartnerBalances:
        """How much we owe vendors, in total and per vendor (accounts payable)."""
        return await accounting.get_partner_balances(
            kind="payable", date_to=date_to, company_id=company_id, limit=limit
        )

    async def get_account_transactions(
        account_id: AccountId = None,
        account_code: AccountCode = None,
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        journal_id: JournalId = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
        limit: Limit = 100,
        offset: Annotated[int, Field(ge=0, description="Lines to skip, to page further.")] = 0,
    ) -> AccountTransactions:
        """Every line of ONE account, oldest first, with a running balance.

        The summary always covers the whole account. With journal_id there is no running balance.
        """
        return await journals.get_account_transactions(
            account_id=account_id,
            account_code=account_code,
            date_from=date_from,
            date_to=date_to,
            journal_id=journal_id,
            company_id=company_id,
            include_draft=include_draft,
            limit=limit,
            offset=offset,
        )

    async def get_general_ledger(
        date_from: PeriodStart = None,
        date_to: PeriodEnd = None,
        company_id: CompanyId = None,
        include_draft: IncludeDraft = False,
        line_limit: Annotated[int, Field(ge=1, le=500)] = 200,
    ) -> GeneralLedger:
        """All accounts with their lines for a period. Large: prefer a short period.

        For one account use get_account_transactions instead.
        """
        return await journals.get_general_ledger(
            date_from=date_from,
            date_to=date_to,
            company_id=company_id,
            include_draft=include_draft,
            line_limit=line_limit,
        )

    add_read_tool(server, "Accounting context", get_accounting_context)
    add_read_tool(server, "Chart of accounts", get_chart_of_accounts)
    add_read_tool(server, "Account balance", get_account_balance)
    add_read_tool(server, "Debit and credit summary", get_debit_credit_summary)
    add_read_tool(server, "Expense summary", get_expense_summary)
    add_read_tool(server, "Trial balance", get_trial_balance)
    add_read_tool(server, "Profit and loss", get_profit_and_loss)
    add_read_tool(server, "Balance sheet", get_balance_sheet)
    add_read_tool(server, "Cash balance", get_cash_balance)
    add_read_tool(server, "Bank balance", get_bank_balance)
    add_read_tool(server, "Customer balances", get_customer_balances)
    add_read_tool(server, "Vendor balances", get_vendor_balances)
    add_read_tool(server, "Account transactions", get_account_transactions)
    add_read_tool(server, "General ledger", get_general_ledger)
