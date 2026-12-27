from decimal import Decimal
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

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
    "readmitted",
    "fee_waived",
    "fee_receipt_cancelled",
    "misc_receipt_cancelled",
    "concession_granted",
    "roll_numbers_generated",
    "college_fee_applied",
    "cancellation_requested",
    "cancellation_rejected",
    "misc_fee_assigned",
    "misc_assignment_cancelled",
]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """The one list envelope: every list endpoint returns this, so the frontend
    has exactly one pagination contract to speak."""

    items: list[T]
    total: int  # matching rows/groups across ALL pages, not just this one
    page: int
    page_size: int


class PageParams(BaseModel):
    """Uniform pagination query params (`Annotated[PageParams, Depends()]` in a
    router). Lookup callers (the frontend's masters dropdowns) pass
    `page_size=1000` explicitly to fetch a whole small table in one request —
    the cap exists so no client can ask for the full 5,000-student list again."""

    page: int = Field(1, ge=1)
    page_size: int = Field(50, ge=1, le=1000)

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def page_of(items: list, total: int, pp: PageParams) -> dict:
    """Shape a service result into the `Page[T]` envelope."""
    return {"items": items, "total": total, "page": pp.page, "page_size": pp.page_size}
