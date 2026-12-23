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
    """Every financial result states exactly what it covers."""

    company: Company
    date_from: date
    date_to: date
    date_basis: Literal["accounting date"] = "accounting date"
    accounting_basis: Literal["accrual"] = "accrual"
    entries: Literal["posted only", "posted and draft"]


class AccountBalance(BaseModel):
    """Amounts are in the company currency. Positive balances are debit, negative are credit."""

    scope: ReportScope
    account: Account
    opening_balance: Decimal
    total_debit: Decimal
    total_credit: Decimal
    net_movement: Decimal
    closing_balance: Decimal
    line_count: int
    notes: list[str]
