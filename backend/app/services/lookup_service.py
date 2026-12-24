"""Look up what a new invoice or entry refers to: partners and taxes."""

from typing import Literal

from app.schemas.operations import Partner, PartnerList, Tax, TaxList
from app.services.base import Domain, OdooQueries, escape_like, text


class LookupService(OdooQueries):
    async def find_partners(
        self, *, search: str, company_id: int | None, limit: int
    ) -> PartnerList:
        company = await self.company(company_id)
        domain: Domain = [
            ["name", "ilike", escape_like(search)],
            ["active", "=", True],
            ["company_id", "in", [False, company.id]],
        ]
        rows = await self.read(
            company,
            "res.partner",
            domain,
            ["name", "email", "city", "customer_rank", "supplier_rank"],
            order="name, id",
            limit=limit + 1,
        )
        return PartnerList(
            partners=[
                Partner(
                    id=row["id"],
                    name=row["name"],
                    email=text(row["email"]),
                    city=text(row["city"]),
                    is_customer=row["customer_rank"] > 0,
                    is_vendor=row["supplier_rank"] > 0,
                )
                for row in rows[:limit]
            ],
            truncated=len(rows) > limit,
        )

    async def get_taxes(
        self, *, use: Literal["sale", "purchase"] | None, company_id: int | None
    ) -> TaxList:
        company = await self.company(company_id)
        rows = await self.read(
            company,
            "account.tax",
            [["type_tax_use", "in", [use] if use else ["sale", "purchase"]], ["active", "=", True]],
            ["name", "type_tax_use", "amount", "amount_type", "price_include"],
            order="type_tax_use, name, id",
        )
        return TaxList(
            company=company.info,
            taxes=[
                Tax(
                    name=row["name"],
                    use=row["type_tax_use"],
                    rate=f"{row['amount']:f}%"
                    if row["amount_type"] in ("percent", "division")
                    else row["amount_type"],
                    included_in_price=bool(row["price_include"]),
                )
                for row in rows
            ],
        )
