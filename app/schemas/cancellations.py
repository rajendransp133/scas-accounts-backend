from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.common import Money


class CancellationRequestIn(BaseModel):
    kind: Literal["fee", "misc"]
    receipt_no: str = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=500)


class CancellationDecisionIn(BaseModel):
    """The reject body — a rejection must say why."""

    reason: str = Field(min_length=1, max_length=500)


class CancellationRequestRow(BaseModel):
    """One request with everything the approvals table shows joined on —
    requester/decider names and the receipt's student + amount."""

    id: str
    kind: str
    receipt_no: str
    reason: str
    status: str
    requested_by: str
    requested_by_name: str
    requested_at: datetime
    decided_by: str | None
    decided_by_name: str | None
    decided_at: datetime | None
    decline_reason: str | None
    student_id: str
    student_name: str
    student_ref: str
    amount: Money
