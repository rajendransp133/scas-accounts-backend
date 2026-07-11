from decimal import Decimal

from pydantic import BaseModel, Field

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


class PaymentResult(BaseModel):
    receipt_no: str
    receipt: GroupedReceipt


class MiscReceiptRequest(BaseModel):
    student_id: str
    fee_label: str = Field(min_length=1, max_length=120)
    amount: Money = Field(gt=0)
    mode: PaymentMode
    concession: Money = Field(default=ZERO, ge=0)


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
    lines: list["FeeReceiptDocLine"]
    total: Money
    cancelled: bool


class FeeReceiptDocLine(BaseModel):
    fee_type: str
    semester_number: int | None
    amount: Money


FeeReceiptDoc.model_rebuild()
