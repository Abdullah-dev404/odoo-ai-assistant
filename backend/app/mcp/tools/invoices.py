"""Customer invoice and vendor bill tools."""

from decimal import Decimal
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_read_tool
from app.mcp.tools.parameters import (
    CompanyId,
    DateFrom,
    DateTo,
    Limit,
    Number,
    PartnerName,
    RecordId,
)
from app.schemas.documents import (
    InvoiceDetails,
    InvoiceKind,
    InvoiceList,
    InvoiceState,
    PaymentStatus,
)
from app.services.base import Order
from app.services.invoice_service import UNPAID, InvoiceService
from app.services.odoo_client import OdooClient

MinTotal = Annotated[
    Decimal | None, Field(ge=0, description="Lowest document total, in company currency.")
]
MaxTotal = Annotated[
    Decimal | None, Field(ge=0, description="Highest document total, in company currency.")
]
Statuses = Annotated[
    list[PaymentStatus] | None, Field(description="Default: every payment status.")
]
States = Annotated[
    list[InvoiceState], Field(min_length=1, description="Default: posted documents only.")
]
CreditNotes = Annotated[bool, Field(description="Also list credit notes, as negative amounts.")]


def register(server: MCPServer[Any], odoo: OdooClient) -> None:
    service = InvoiceService(odoo)

    async def get_customer_invoices(
        partner_name: PartnerName = None,
        date_from: DateFrom = None,
        date_to: DateTo = None,
        payment_statuses: Statuses = None,
        states: States = ["posted"],  # noqa: B006
        min_total: MinTotal = None,
        max_total: MaxTotal = None,
        include_credit_notes: CreditNotes = False,
        order: Order = "newest",
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> InvoiceList:
        """List customer invoices by INVOICE date. The totals cover all matching invoices.

        For what is still owed use get_unpaid_invoices or get_customer_balances.
        """
        return await service.get_invoices(
            kind="customer",
            partner_name=partner_name,
            date_from=date_from,
            date_to=date_to,
            payment_statuses=payment_statuses,
            invoice_states=states,
            min_total=min_total,
            max_total=max_total,
            include_credit_notes=include_credit_notes,
            order=order,
            company_id=company_id,
            limit=limit,
        )

    async def get_vendor_bills(
        partner_name: PartnerName = None,
        date_from: DateFrom = None,
        date_to: DateTo = None,
        payment_statuses: Statuses = None,
        states: States = ["posted"],  # noqa: B006
        min_total: MinTotal = None,
        max_total: MaxTotal = None,
        include_credit_notes: CreditNotes = False,
        order: Order = "newest",
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> InvoiceList:
        """List vendor bills by BILL date. The totals cover all matching bills."""
        return await service.get_invoices(
            kind="vendor",
            partner_name=partner_name,
            date_from=date_from,
            date_to=date_to,
            payment_statuses=payment_statuses,
            invoice_states=states,
            min_total=min_total,
            max_total=max_total,
            include_credit_notes=include_credit_notes,
            order=order,
            company_id=company_id,
            limit=limit,
        )

    async def get_unpaid_invoices(
        kind: InvoiceKind,
        partner_name: PartnerName = None,
        date_from: DateFrom = None,
        date_to: DateTo = None,
        min_total: MinTotal = None,
        max_total: MaxTotal = None,
        order: Order = "oldest",
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> InvoiceList:
        """Unpaid or partly paid customer invoices or vendor bills, due or not yet due.

        `total_due` is the amount still open. Use order "oldest" or "largest" with limit 1 to
        answer "which is the oldest / largest".
        """
        return await service.get_invoices(
            kind=kind,
            payment_statuses=UNPAID,
            partner_name=partner_name,
            date_from=date_from,
            date_to=date_to,
            min_total=min_total,
            max_total=max_total,
            order=order,
            company_id=company_id,
            limit=limit,
        )

    async def get_overdue_invoices(
        kind: InvoiceKind,
        partner_name: PartnerName = None,
        min_total: MinTotal = None,
        max_total: MaxTotal = None,
        order: Order = "oldest",
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> InvoiceList:
        """Unpaid customer invoices or vendor bills whose due date has passed."""
        return await service.get_invoices(
            kind=kind,
            overdue_only=True,
            partner_name=partner_name,
            min_total=min_total,
            max_total=max_total,
            order=order,
            company_id=company_id,
            limit=limit,
        )

    async def get_invoice_details(
        invoice_id: RecordId = None, number: Number = None, company_id: CompanyId = None
    ) -> InvoiceDetails:
        """One invoice, bill or credit note: lines, taxes, amounts and applied payments."""
        return await service.get_invoice_details(
            invoice_id=invoice_id, number=number, company_id=company_id
        )

    add_read_tool(server, "Customer invoices", get_customer_invoices)
    add_read_tool(server, "Vendor bills", get_vendor_bills)
    add_read_tool(server, "Unpaid invoices", get_unpaid_invoices)
    add_read_tool(server, "Overdue invoices", get_overdue_invoices)
    add_read_tool(server, "Invoice details", get_invoice_details)
