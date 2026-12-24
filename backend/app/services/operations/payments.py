"""Register payments against invoices and bills, through Odoo's own payment wizard."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from app.schemas.operations import OperationResult, Proposal
from app.services.base import day, name_of, record_domain
from app.services.errors import InvalidRequestError, OdooUnknownOutcomeError
from app.services.operations.common import MOVE, Operation, Prepared, facts, move_label

PAYMENT = "account.payment"
WIZARD = "account.payment.register"


class PaymentRequest(BaseModel):
    invoice_id: int | None = None
    number: str | None = None
    amount: Decimal | None = Field(default=None, gt=0, max_digits=15, decimal_places=6)
    payment_date: date | None = None
    journal: str | None = None
    memo: str | None = None
    company_id: int | None = None


class RegisterPayment(Operation[PaymentRequest]):
    request_type = PaymentRequest
    move_type: str
    noun: str
    direction: str

    async def prepare(self, request: PaymentRequest) -> Prepared:
        domain, what = record_domain(request.invoice_id, request.number, self.noun)
        company = await self.company(request.company_id)
        row = await self.one(
            company,
            MOVE,
            [*domain, ["company_id", "=", company.id], ["move_type", "=", self.move_type]],
            [
                "name",
                "state",
                "partner_id",
                "currency_id",
                "ref",
                "amount_total",
                "amount_residual",
                "payment_state",
                "invoice_date_due",
            ],
            what,
        )
        label = move_label(row)
        currency_id, currency = row["currency_id"]
        due = company.money(row["amount_residual"], currency_id)
        if row["state"] != "posted":
            raise InvalidRequestError(f"{label} is {row['state']}. Post it before paying it.")
        if row["payment_state"] == "blocked":
            raise InvalidRequestError(f"Payment of {label} is blocked in Odoo.")
        if due <= 0:
            raise InvalidRequestError(f"Nothing is due on {label}.")
        amount = self.exact(company, request.amount, currency_id) if request.amount else due
        if amount > due:
            raise InvalidRequestError(
                f"{amount} is more than the {due} {currency} still due on {label}."
            )
        payment_date = request.payment_date or await self.today()
        await self.check_lock_date(company, payment_date)
        journal = await self.journal(company, ["bank", "cash", "credit"], request.journal)

        warnings = await self.date_warnings(payment_date)
        similar = await self.read(
            company,
            PAYMENT,
            [
                ["company_id", "=", company.id],
                ["partner_id", "=", row["partner_id"][0]],
                ["amount", "=", float(amount)],
                ["currency_id", "=", currency_id],
                ["date", "=", payment_date.isoformat()],
                ["state", "not in", ["canceled", "rejected"]],
            ],
            ["name"],
        )
        if similar:
            labels = ", ".join(move_label(payment) for payment in similar)
            warnings.insert(
                0, f"Possible duplicate: {labels} has the same partner, date and amount."
            )
        return Prepared(
            company,
            Proposal(
                title=f"Register payment for {label}",
                effect=f"Records money {self.direction} in Odoo and matches it with {label}. "
                "It does not move any money at the bank.",
                company=company.info,
                facts=facts(
                    ("Partner", name_of(row["partner_id"])),
                    ("Amount", amount),
                    ("Currency", currency),
                    ("Due before", due),
                    ("Due after", due - amount),
                    ("Payment date", payment_date),
                    ("Journal", journal["name"]),
                    ("Memo", request.memo),
                ),
                warnings=warnings,
            ),
            {
                "id": row["id"],
                "partner_id": row["partner_id"][0],
                "amount": str(amount),
                "wizard": {
                    "amount": float(amount),
                    "currency_id": currency_id,
                    "payment_date": payment_date.isoformat(),
                    "journal_id": journal["id"],
                    # One payment also for an invoice with instalments; what is left stays open.
                    "group_payment": True,
                    "payment_difference_handling": "open",
                    **({"communication": request.memo} if request.memo else {}),
                },
            },
        )

    async def apply(self, prepared: Prepared) -> int:
        plan, company = prepared.plan, prepared.company
        context = {"active_model": MOVE, "active_ids": [plan["id"]]}
        after_id = await self.newest_id(company, PAYMENT)
        wizard = await self.write(
            company, WIZARD, "create", context=context, vals_list=[plan["wizard"]]
        )
        try:
            action = await self.write(company, WIZARD, "action_create_payments", wizard, context)
        except OdooUnknownOutcomeError:
            return await self.find_new(
                company,
                PAYMENT,
                after_id,
                [["partner_id", "=", plan["partner_id"]], ["amount", "=", float(plan["amount"])]],
            )
        return int(action["res_id"])

    async def read_back(self, prepared: Prepared, record_id: int) -> OperationResult:
        company = prepared.company
        payment = await self.one(
            company,
            PAYMENT,
            [["id", "=", record_id]],
            ["name", "state", "amount", "currency_id", "date"],
            f"payment with ID {record_id}",
        )
        invoice = await self.one(
            company,
            MOVE,
            [["id", "=", prepared.plan["id"]]],
            ["name", "amount_residual", "currency_id", "payment_state"],
            "invoice",
        )
        amount = company.money(payment["amount"], payment["currency_id"][0])
        due = company.money(invoice["amount_residual"], invoice["currency_id"][0])
        notes = []
        if amount != Decimal(prepared.plan["amount"]):
            notes.append(f"Odoo recorded {amount} instead of the confirmed amount. Check it.")
        return OperationResult(
            record_id=record_id,
            reference=move_label(payment),
            status=payment["state"],
            facts=facts(
                ("Amount", amount),
                ("Currency", payment["currency_id"][1]),
                ("Payment date", day(payment["date"])),
                (f"Still due on {move_label(invoice)}", due),
            ),
            notes=notes,
        )


class RegisterCustomerPayment(RegisterPayment):
    name = "register_customer_payment"
    move_type = "out_invoice"
    noun = "customer invoice"
    direction = "received"


class RegisterVendorPayment(RegisterPayment):
    name = "register_vendor_payment"
    move_type = "in_invoice"
    noun = "vendor bill"
    direction = "paid"
