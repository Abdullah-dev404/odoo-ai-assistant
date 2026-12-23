"""Open items and what they are matched with."""

import asyncio
from typing import Literal

from app.schemas.documents import (
    OpenItem,
    OpenItemList,
    ReconciliationLine,
    ReconciliationStatus,
)
from app.services.accounting_service import LINE, AccountingService, ledger_domain
from app.services.base import (
    Domain,
    OdooQueries,
    day,
    escape_like,
    name_of,
    record_domain,
    text,
)
from app.services.errors import InvalidRequestError
from app.services.journal_service import MOVE, number_of
from app.services.odoo_client import OdooClient

STATEMENT_LINE = "account.bank.statement.line"


class ReconciliationService(OdooQueries):
    def __init__(self, odoo: OdooClient) -> None:
        super().__init__(odoo)
        self._accounting = AccountingService(odoo)

    async def get_unreconciled(
        self,
        *,
        source: Literal["ledger", "bank_statement"] = "ledger",
        company_id: int | None = None,
        account_id: int | None = None,
        account_code: str | None = None,
        partner_name: str | None = None,
        limit: int = 50,
    ) -> OpenItemList:
        company = await self.company(company_id)
        partner: Domain = []
        if partner_name:
            partner = [["partner_id.complete_name", "ilike", escape_like(partner_name)]]
        if source == "bank_statement":
            if account_id is not None or account_code is not None:
                raise InvalidRequestError("Bank statement lines cannot be filtered by account.")
            return await self._bank_lines(company_id, partner, limit)

        domain = [
            *ledger_domain(company, False),
            ["account_id.reconcile", "=", True],
            ["reconciled", "=", False],
            ["amount_residual", "!=", 0],
            *partner,
        ]
        if account_id is not None or account_code is not None:
            account = await self._accounting.account(company, account_id, account_code)
            domain.append(["account_id", "=", account.id])
        fields = [
            "date",
            "date_maturity",
            "move_name",
            "account_id",
            "partner_id",
            "name",
            "balance",
            "amount_residual",
        ]
        rows, (sums,) = await asyncio.gather(
            self.read(company, LINE, domain, fields, order="date, id", limit=limit),
            self.group(company, LINE, domain, ["amount_residual:sum", "__count"]),
        )
        return OpenItemList(
            company=company.info,
            source=source,
            items=[
                OpenItem(
                    line_id=row["id"],
                    date=row["date"],
                    due_date=day(row["date_maturity"]),
                    entry=row["move_name"],
                    account=row["account_id"][1],
                    partner=name_of(row["partner_id"]),
                    description=text(row["name"]),
                    amount=company.money(row["balance"]),
                    open_amount=company.money(row["amount_residual"]),
                )
                for row in rows
            ],
            total_matching=sums["__count"],
            total_open=company.money(sums["amount_residual:sum"]),
            truncated=sums["__count"] > len(rows),
        )

    async def _bank_lines(
        self, company_id: int | None, partner: Domain, limit: int
    ) -> OpenItemList:
        """Statement lines still parked in the bank's suspense account."""
        company = await self.company(company_id)
        # Read the suspense side from the ledger: it is always in company currency.
        journals = await self.read(
            company,
            "account.journal",
            [["type", "in", ["bank", "cash", "credit"]], ["company_id", "=", company.id]],
            ["suspense_account_id"],
        )
        suspense = sorted(
            {j["suspense_account_id"][0] for j in journals if j["suspense_account_id"]}
        )
        statement = await self.read(
            company,
            STATEMENT_LINE,
            [
                ["company_id", "=", company.id],
                ["is_reconciled", "=", False],
                ["move_id.state", "=", "posted"],
                *partner,
            ],
            ["move_id", "payment_ref"],
        )
        moves = {row["move_id"][0]: row for row in statement}
        domain: Domain = [["move_id", "in", sorted(moves)], ["account_id", "in", suspense]]
        fields = ["date", "move_id", "move_name", "account_id", "partner_id", "balance"]
        rows, (sums,) = await asyncio.gather(
            self.read(company, LINE, domain, fields, order="date, id", limit=limit),
            self.group(company, LINE, domain, ["balance:sum", "__count"]),
        )
        return OpenItemList(
            company=company.info,
            source="bank_statement",
            items=[
                OpenItem(
                    line_id=row["id"],
                    date=row["date"],
                    due_date=None,
                    entry=row["move_name"],
                    account=row["account_id"][1],
                    partner=name_of(row["partner_id"]),
                    description=text(moves[row["move_id"][0]]["payment_ref"]),
                    # Credit in suspense means money came in, so flip the sign.
                    amount=-company.money(row["balance"]),
                    open_amount=-company.money(row["balance"]),
                )
                for row in rows
            ],
            total_matching=sums["__count"],
            total_open=-company.money(sums["balance:sum"]),
            truncated=sums["__count"] > len(rows),
        )

    async def get_reconciliation_status(
        self,
        *,
        entry_id: int | None = None,
        number: str | None = None,
        company_id: int | None = None,
    ) -> ReconciliationStatus:
        domain, what = record_domain(entry_id, number, "journal entry")
        company = await self.company(company_id)
        move = await self.one(
            company, MOVE, [*domain, ["company_id", "=", company.id]], ["name", "state"], what
        )
        lines = await self.read(
            company,
            LINE,
            [["move_id", "=", move["id"]], ["account_id.reconcile", "=", True]],
            ["account_id", "partner_id", "balance", "amount_residual", "matching_number"],
        )
        numbers = sorted({line["matching_number"] for line in lines if line["matching_number"]})
        matched = (
            await self.read(
                company,
                LINE,
                [
                    ["company_id", "=", company.id],
                    ["matching_number", "in", numbers],
                    ["move_id", "!=", move["id"]],
                ],
                ["move_name", "matching_number", "account_id"],
            )
            if numbers
            else []
        )
        result = []
        for line in lines:
            amount = company.money(line["balance"])
            open_amount = company.money(line["amount_residual"])
            status: Literal["reconciled", "partially reconciled", "not reconciled"]
            if not line["matching_number"]:
                status = "not reconciled"
            else:
                status = "partially reconciled" if open_amount else "reconciled"
            result.append(
                ReconciliationLine(
                    line_id=line["id"],
                    account=line["account_id"][1],
                    partner=name_of(line["partner_id"]),
                    amount=amount,
                    open_amount=open_amount,
                    status=status,
                    matched_with=sorted(
                        {
                            m["move_name"]
                            for m in matched
                            if m["matching_number"] == line["matching_number"]
                            and m["account_id"] == line["account_id"]
                        }
                    ),
                )
            )
        return ReconciliationStatus(
            company=company.info,
            entry_id=move["id"],
            entry=number_of(move),
            state=move["state"],
            lines=result,
        )
