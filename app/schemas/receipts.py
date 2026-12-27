from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import Money, PaymentMode
from app.schemas.students import GroupedReceipt

ZERO = Decimal("0.00")


class PaymentLine(BaseModel):
    ledger_id: str
    amount_paid: Money = Field(gt=0)
    # A waiver granted at the moment of collection — pulls the ledger's
    # amount_due down first (audited), then the payment is validated against
    # the newly-lowered balance. Zero by default: most payments carry none.
    concession: Money = Field(default=ZERO, ge=0)


class RecordPaymentRequest(BaseModel):
    """No receipt_no: the server mints it. The old client-side `nextReceiptNo()`
    was a max+1 read, which hands two concurrent cashiers the same number."""

    lines: list[PaymentLine] = Field(min_length=1)
    mode: PaymentMode
    # Mandatory when mode == "upi" — enforced in services/payments.py, not here
    # (that's this codebase's home for cross-field business rules).
    upi_txn_time: datetime | None = None
    upi_payee_name: str | None = Field(default=None, max_length=120)
    upi_txn_id: str | None = Field(default=None, max_length=64)


class PaymentResult(BaseModel):
    receipt_no: str
    receipt: GroupedReceipt


class MiscReceiptRequest(BaseModel):
    """No free-text particulars: the purpose comes from the `misc_fee_types`
    master, so misc collections can be reported per type like ladder fees."""

    student_id: str
    # Required for an ad-hoc receipt. When `ledger_id` is set the purpose comes
    # from the misc due's assignment and this may be omitted.
    misc_fee_type_code: str | None = Field(default=None, min_length=1, max_length=32)
    # The bulk-assigned misc due this receipt settles; omit for an ad-hoc charge.
    ledger_id: str | None = None
    amount: Money = Field(gt=0)
    mode: PaymentMode
    concession: Money = Field(default=ZERO, ge=0)
    upi_txn_time: datetime | None = None
    upi_payee_name: str | None = Field(default=None, max_length=120)
    upi_txn_id: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def _type_or_due(self) -> "MiscReceiptRequest":
        if self.misc_fee_type_code is None and self.ledger_id is None:
            raise ValueError("Give a misc fee type, or the misc due being settled.")
        return self


class CancelRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class FeeReceiptDoc(BaseModel):
    """Exactly the props `components/pdf/receiptDocs.tsx` already takes, so the
    PDF layer needs no changes."""

    receiptNo: str
    date: str
    studentName: str
    rollNo: str
    course: str
    batch: str
    mode: PaymentMode
    upi_txn_time: str | None = None
    upi_payee_name: str | None = None
    upi_txn_id: str | None = None
    lines: list["FeeReceiptDocLine"]
    total: Money
    cancelled: bool


class FeeReceiptDocLine(BaseModel):
    fee_type: str
    label: str | None = None
    semester_number: int | None
    amount: Money


FeeReceiptDoc.model_rebuild()
