"""Payment tools."""

from typing import Annotated, Any, Literal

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
from app.schemas.documents import PaymentList, PaymentStatusResult
from app.services.invoice_service import InvoiceService
from app.services.odoo_client import OdooClient
from app.services.payment_service import PaymentService

PaymentStates = Annotated[
    list[Literal["draft", "paid", "reconciled", "canceled", "rejected"]],
    Field(min_length=1, description="Default: payments that took effect."),
]


def register(server: MCPServer[Any], odoo: OdooClient) -> None:
    payments = PaymentService(odoo)
    invoices = InvoiceService(odoo)

    async def get_customer_payments(
        partner_name: PartnerName = None,
        date_from: DateFrom = None,
        date_to: DateTo = None,
        states: PaymentStates = ["paid", "reconciled"],  # noqa: B006
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> PaymentList:
        """Payments received from customers, and refunds sent to them, by payment date."""
        return await payments.get_payments(
            kind="customer",
            partner_name=partner_name,
            date_from=date_from,
            date_to=date_to,
            payment_states=states,
            company_id=company_id,
            limit=limit,
        )

    async def get_vendor_payments(
        partner_name: PartnerName = None,
        date_from: DateFrom = None,
        date_to: DateTo = None,
        states: PaymentStates = ["paid", "reconciled"],  # noqa: B006
        company_id: CompanyId = None,
        limit: Limit = 50,
    ) -> PaymentList:
        """Payments sent to vendors, and refunds received from them, by payment date."""
        return await payments.get_payments(
            kind="vendor",
            partner_name=partner_name,
            date_from=date_from,
            date_to=date_to,
            payment_states=states,
            company_id=company_id,
            limit=limit,
        )

    async def get_payment_status(
        invoice_id: RecordId = None, number: Number = None, company_id: CompanyId = None
    ) -> PaymentStatusResult:
        """Whether ONE invoice or bill is paid, what is still due, and what was applied to it."""
        return await invoices.get_payment_status(
            invoice_id=invoice_id, number=number, company_id=company_id
        )

    add_read_tool(server, "Customer payments", get_customer_payments)
    add_read_tool(server, "Vendor payments", get_vendor_payments)
    add_read_tool(server, "Payment status", get_payment_status)
