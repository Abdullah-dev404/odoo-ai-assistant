from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

AccountType = Literal[
    "asset_receivable",
    "asset_cash",
    "asset_current",
    "asset_non_current",
    "asset_prepayments",
    "asset_fixed",
    "liability_payable",
    "liability_credit_card",
    "liability_current",
    "liability_non_current",
    "equity",
    "equity_unaffected",
    "equity_retained",
    "income",
    "income_other",
    "expense",
    "expense_other",
    "expense_depreciation",
    "expense_direct_cost",
    "off_balance",
]


class Company(BaseModel):
    id: int
    name: str
    currency: str


class Account(BaseModel):
    id: int
    code: str
    name: str
    account_type: str


class ChartOfAccounts(BaseModel):
    company: Company
    accounts: list[Account]
    total_matching: int
    truncated: bool


class ReportScope(BaseModel):
    """Every financial result states exactly what it covers. Amounts: company currency."""

    company: Company
    date_from: date | None  # None: since the first entry
    date_to: date
    date_basis: Literal["accounting date"] = "accounting date"
    accounting_basis: Literal["accrual"] = "accrual"
    entries: Literal["posted only", "posted and draft"]


class AccountBalance(BaseModel):
    """Positive balances are debit, negative are credit."""

    scope: ReportScope
    account: Account
    opening_balance: Decimal
    total_debit: Decimal
    total_credit: Decimal
    net_movement: Decimal
    closing_balance: Decimal
    line_count: int
    notes: list[str]


class MovementRow(BaseModel):
    id: int | str | None
    name: str
    debit: Decimal
    credit: Decimal
    net: Decimal
    line_count: int


class MovementSummary(BaseModel):
    """Movements within the period only: these are not balances."""

    scope: ReportScope
    grouped_by: str
    rows: list[MovementRow]
    total_debit: Decimal
    total_credit: Decimal
    net_movement: Decimal
    truncated: bool
    notes: list[str]


class TrialBalanceRow(BaseModel):
    account: Account
    opening_balance: Decimal
    debit: Decimal
    credit: Decimal
    closing_balance: Decimal


class TrialBalance(BaseModel):
    """Positive balances are debit, negative are credit."""

    scope: ReportScope
    rows: list[TrialBalanceRow]
    undistributed_prior_earnings: Decimal
    total_opening: Decimal
    total_debit: Decimal
    total_credit: Decimal
    total_closing: Decimal
    is_balanced: bool
    notes: list[str]


class StatementLine(BaseModel):
    name: str
    code: str | None = None
    amount: Decimal


class StatementSection(BaseModel):
    name: str
    lines: list[StatementLine]
    total: Decimal


class ProfitAndLoss(BaseModel):
    """Income and costs are both shown as positive amounts; profits can be negative."""

    scope: ReportScope
    revenue: StatementSection
    cost_of_revenue: StatementSection
    gross_profit: Decimal
    operating_expenses: StatementSection
    other_income: StatementSection
    depreciation: StatementSection
    other_expenses: StatementSection
    net_profit: Decimal
    notes: list[str]


class BalanceSheet(BaseModel):
    """Assets are positive when debit; liabilities and equity are positive when credit."""

    scope: ReportScope
    assets: list[StatementSection]
    liabilities: list[StatementSection]
    equity: StatementSection
    total_assets: Decimal
    total_liabilities: Decimal
    total_equity: Decimal
    is_balanced: bool
    notes: list[str]


class LiquidityRow(BaseModel):
    account: Account
    journals: list[str]
    balance: Decimal
    foreign_currency: str | None = None
    foreign_balance: Decimal | None = None


class LiquidityBalance(BaseModel):
    scope: ReportScope
    kind: Literal["cash", "bank"]
    rows: list[LiquidityRow]
    total: Decimal
    notes: list[str]


class PartnerBalance(BaseModel):
    partner_id: int | None
    partner: str
    balance: Decimal


class PartnerBalances(BaseModel):
    """Positive: the customer owes us, or we owe the vendor. Negative: the reverse."""

    scope: ReportScope
    kind: Literal["receivable", "payable"]
    rows: list[PartnerBalance]
    total: Decimal
    truncated: bool
    notes: list[str]


class LedgerLine(BaseModel):
    id: int
    date: date
    entry_id: int
    entry: str
    state: str
    account: str
    partner: str | None
    description: str | None
    reference: str | None
    debit: Decimal
    credit: Decimal
    running_balance: Decimal | None = None
    foreign_currency: str | None = None
    foreign_amount: Decimal | None = None


class AccountTransactions(BaseModel):
    summary: AccountBalance
    lines: list[LedgerLine]
    offset: int
    truncated: bool


class LedgerAccount(BaseModel):
    summary: TrialBalanceRow
    lines: list[LedgerLine]


class GeneralLedger(BaseModel):
    scope: ReportScope
    accounts: list[LedgerAccount]
    lines_truncated: bool
    notes: list[str]


class JournalEntrySummary(BaseModel):
    id: int
    number: str
    date: date
    journal: str
    partner: str | None
    reference: str | None
    type: str
    state: str
    amount: Decimal
    currency: str
    amount_company_currency: Decimal


class JournalEntryList(BaseModel):
    company: Company
    entries: list[JournalEntrySummary]
    total_matching: int
    truncated: bool


class JournalEntry(BaseModel):
    company: Company
    entry: JournalEntrySummary
    lines: list[LedgerLine]
    total_debit: Decimal
    total_credit: Decimal
    is_balanced: bool


class CompanyPeriod(BaseModel):
    company: Company
    fiscal_year_from: date
    fiscal_year_to: date


class AccountingContext(BaseModel):
    today: date
    companies: list[CompanyPeriod]
