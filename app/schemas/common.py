from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, PlainSerializer

# Money crosses the wire as a JSON *number*, not a string. Pydantic serialises a
# bare Decimal to a string, which would reach the frontend's <Money> component as
# "45000.00" and render as NaN. Decimal in, number out.
Money = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]

Role = Literal["admin", "accounts"]
CourseLevel = Literal["UG", "PG", "B.Ed", "NCVERT"]
StudentStatus = Literal[
    "provisional",
    "active",
    "admission_cancelled",
    "dropout_initiated",
    "dropout_cleared",
    "dropout_pending_dues",
    "graduated",
]
Gender = Literal["male", "female", "other"]
# No longer a closed Literal: fee types are rows in the `fee_types` master
# table (editable under Masters), enforced by a foreign key rather than a
# fixed code list. `admission` and `dropout_processing` remain intrinsic to
# the lifecycle workflows, but any other code is just a string the frontend
# resolves to a label via `GET /fee-types`.
FeeType = str
PaymentMode = Literal["cash", "upi"]
ReceiptStatus = Literal["active", "cancelled"]
LedgerStatus = Literal["unpaid", "partial", "paid"]
AuditAction = Literal[
    "student_updated",
    "admission_cancelled",
    "promoted",
    "graduated",
    "dropout_initiated",
    "fee_waived",
    "fee_receipt_cancelled",
    "misc_receipt_cancelled",
    "concession_granted",
    "roll_numbers_generated",
]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)
