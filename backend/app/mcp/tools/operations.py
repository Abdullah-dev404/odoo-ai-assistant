"""Tools that prepare a change, and the one that makes it.

The AI can only prepare. `execute_confirmed_operation` is not marked read-only, so the chat never
offers it to the AI; the web backend calls it after the user's click on Confirm.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from app.mcp.registry import add_proposal_tool, add_write_tool
from app.mcp.tools.parameters import CompanyId, Number, RecordId
from app.schemas.operations import OperationResult, PreparedOperation
from app.services.operations.documents import (
    DocumentLine,
    DocumentRequest,
    DocumentSelection,
    UpdateRequest,
)
from app.services.operations.entries import (
    EntryLine,
    EntryRequest,
    EntrySelection,
    ReverseRequest,
)
from app.services.operations.matching import ReconcileRequest
from app.services.operations.payments import PaymentRequest
from app.services.operations.service import OperationService

PartnerFullName = Annotated[
    str | None,
    Field(min_length=1, max_length=100, description="Customer or vendor, as the user named it."),
]
PartnerId = Annotated[
    int | None,
    Field(gt=0, description="From find_partners, instead of the name when several match."),
]
InvoiceDate = Annotated[date | None, Field(description="Date on the document. Default: today.")]
DueDate = Annotated[date | None, Field(description="Default: Odoo's payment terms.")]
Currency = Annotated[
    str | None,
    Field(pattern="^[A-Za-z]{3}$", description="Such as EUR. Default: chosen by Odoo."),
]
Journal = Annotated[
    str | None,
    Field(min_length=1, max_length=64, description="Name or code. Only if the user named one."),
]
Reference = Annotated[str | None, Field(min_length=1, max_length=200)]
Lines = Annotated[list[DocumentLine], Field(min_length=1, max_length=50)]


def register(server: MCPServer[Any], service: OperationService) -> None:
    async def create_customer_invoice(
        lines: Lines,
        partner_name: PartnerFullName = None,
        partner_id: PartnerId = None,
        invoice_date: InvoiceDate = None,
        due_date: DueDate = None,
        reference: Reference = None,
        currency: Currency = None,
        journal: Journal = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare a new draft customer invoice for the user to confirm."""
        request = DocumentRequest(
            lines=lines,
            partner_name=partner_name,
            partner_id=partner_id,
            invoice_date=invoice_date,
            due_date=due_date,
            reference=reference,
            currency=currency,
            journal=journal,
            company_id=company_id,
        )
        return await service.propose("create_customer_invoice", request)

    async def create_vendor_bill(
        lines: Lines,
        partner_name: PartnerFullName = None,
        partner_id: PartnerId = None,
        invoice_date: InvoiceDate = None,
        due_date: DueDate = None,
        reference: Annotated[
            str | None,
            Field(min_length=1, max_length=200, description="The vendor's own bill number."),
        ] = None,
        currency: Currency = None,
        journal: Journal = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare a new draft vendor bill for the user to confirm."""
        request = DocumentRequest(
            lines=lines,
            partner_name=partner_name,
            partner_id=partner_id,
            invoice_date=invoice_date,
            due_date=due_date,
            reference=reference,
            currency=currency,
            journal=journal,
            company_id=company_id,
        )
        return await service.propose("create_vendor_bill", request)

    async def update_invoice(
        invoice_id: RecordId = None,
        number: Number = None,
        invoice_date: Annotated[date | None, Field(description="New document date.")] = None,
        due_date: Annotated[date | None, Field(description="New due date.")] = None,
        reference: Reference = None,
        lines: Annotated[
            list[DocumentLine] | None,
            Field(
                min_length=1,
                max_length=50,
                description="Replaces ALL lines, so repeat the ones that stay.",
            ),
        ] = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare a change to a DRAFT invoice, bill or credit note for the user to confirm.

        Give only what changes. Look the document up first with get_invoice_details.
        """
        request = UpdateRequest(
            invoice_id=invoice_id,
            number=number,
            invoice_date=invoice_date,
            due_date=due_date,
            reference=reference,
            lines=lines,
            company_id=company_id,
        )
        return await service.propose("update_invoice", request)

    async def cancel_invoice(
        invoice_id: RecordId = None, number: Number = None, company_id: CompanyId = None
    ) -> PreparedOperation:
        """Prepare cancelling a DRAFT invoice, bill or credit note for the user to confirm.

        A posted one is corrected with a credit note: reverse_journal_entry.
        """
        request = DocumentSelection(invoice_id=invoice_id, number=number, company_id=company_id)
        return await service.propose("cancel_invoice", request)

    async def create_journal_entry(
        lines: Annotated[
            list[EntryLine],
            Field(min_length=2, max_length=50, description="Total debit must equal total credit."),
        ],
        entry_date: Annotated[
            date | None, Field(description="Accounting date. Default: today.")
        ] = None,
        reference: Reference = None,
        journal: Journal = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare a new draft journal entry, in company currency, for the user to confirm.

        For invoices, bills and payments use their own tools instead.
        """
        request = EntryRequest(
            lines=lines,
            entry_date=entry_date,
            reference=reference,
            journal=journal,
            company_id=company_id,
        )
        return await service.propose("create_journal_entry", request)

    async def post_journal_entry(
        entry_id: RecordId = None, number: Number = None, company_id: CompanyId = None
    ) -> PreparedOperation:
        """Prepare posting a draft entry, invoice, bill or credit note for the user to confirm.

        Drafts usually have no number yet, so use the ID.
        """
        request = EntrySelection(entry_id=entry_id, number=number, company_id=company_id)
        return await service.propose("post_journal_entry", request)

    async def reverse_journal_entry(
        entry_id: RecordId = None,
        number: Number = None,
        reversal_date: Annotated[date | None, Field(description="Default: today.")] = None,
        reason: Annotated[str | None, Field(min_length=1, max_length=200)] = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare reversing a POSTED entry for the user to confirm.

        For a posted invoice or bill this prepares a draft credit note for the full amount.
        """
        request = ReverseRequest(
            entry_id=entry_id,
            number=number,
            reversal_date=reversal_date,
            reason=reason,
            company_id=company_id,
        )
        return await service.propose("reverse_journal_entry", request)

    Amount = Annotated[
        Decimal | None,
        Field(
            gt=0,
            max_digits=15,
            decimal_places=6,
            description="In the document's currency. Default: everything still due.",
        ),
    ]
    PaymentDate = Annotated[date | None, Field(description="Default: today.")]
    PaymentJournal = Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=64,
            description="Bank or cash journal, name or code. Needed if there are several.",
        ),
    ]

    async def register_customer_payment(
        invoice_id: RecordId = None,
        number: Number = None,
        amount: Amount = None,
        payment_date: PaymentDate = None,
        journal: PaymentJournal = None,
        memo: Reference = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare recording money received for one posted customer invoice."""
        request = PaymentRequest(
            invoice_id=invoice_id,
            number=number,
            amount=amount,
            payment_date=payment_date,
            journal=journal,
            memo=memo,
            company_id=company_id,
        )
        return await service.propose("register_customer_payment", request)

    async def register_vendor_payment(
        invoice_id: RecordId = None,
        number: Number = None,
        amount: Amount = None,
        payment_date: PaymentDate = None,
        journal: PaymentJournal = None,
        memo: Reference = None,
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare recording money paid for one posted vendor bill."""
        request = PaymentRequest(
            invoice_id=invoice_id,
            number=number,
            amount=amount,
            payment_date=payment_date,
            journal=journal,
            memo=memo,
            company_id=company_id,
        )
        return await service.propose("register_vendor_payment", request)

    async def reconcile_transactions(
        line_ids: Annotated[
            list[Annotated[int, Field(gt=0)]],
            Field(
                min_length=2,
                max_length=50,
                description="line_id values from get_unreconciled_transactions.",
            ),
        ],
        company_id: CompanyId = None,
    ) -> PreparedOperation:
        """Prepare matching open items of one account, such as a payment with its invoice.

        Bank statement lines are matched in Odoo's bank reconciliation screen, not here.
        """
        request = ReconcileRequest(line_ids=line_ids, company_id=company_id)
        return await service.propose("reconcile_transactions", request)

    async def execute_confirmed_operation(
        seal: Annotated[str, Field(max_length=100_000)],
    ) -> OperationResult:
        """Make a prepared change. Only for the web backend, after the user confirmed it."""
        return await service.execute(seal)

    add_proposal_tool(server, "New customer invoice", create_customer_invoice)
    add_proposal_tool(server, "New vendor bill", create_vendor_bill)
    add_proposal_tool(server, "Change draft", update_invoice)
    add_proposal_tool(server, "Cancel draft", cancel_invoice)
    add_proposal_tool(server, "New journal entry", create_journal_entry)
    add_proposal_tool(server, "Post entry", post_journal_entry)
    add_proposal_tool(server, "Reverse entry", reverse_journal_entry)
    add_proposal_tool(server, "Customer payment", register_customer_payment)
    add_proposal_tool(server, "Vendor payment", register_vendor_payment)
    add_proposal_tool(server, "Reconcile", reconcile_transactions)
    add_write_tool(server, "Execute confirmed operation", execute_confirmed_operation)
