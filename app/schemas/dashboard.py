from datetime import datetime

from pydantic import BaseModel

from app.schemas.common import Money


class MonthPoint(BaseModel):
    month: str  # "Jan 25"
    amount: Money


class NamedCount(BaseModel):
    name: str
    value: int


class DeptCollection(BaseModel):
    department: str
    collected: Money
    outstanding: Money


class PaymentModeAmount(BaseModel):
    mode: str  # "cash" | "upi"
    amount: Money


class Progress(BaseModel):
    total_students: int
    active_students: int
    total_collected: Money
    outstanding_dues: Money
    # Outstanding with the dropout leg excluded — what is still collectible
    # from students who are actually here.
    outstanding_excl_dropouts: Money
    collection_rate: float  # percent of everything charged that has been collected

    monthly_collections: list[MonthPoint]
    fee_status_split: list[NamedCount]  # unpaid / partial / paid ledger-line counts
    by_department: list[DeptCollection]
    by_student_status: list[NamedCount]
    payment_mode_split: list[PaymentModeAmount]  # all-time, fee + misc receipts


class AuditLogRow(BaseModel):
    id: str
    action: str
    student_id: str | None
    student_name: str | None
    student_ref: str | None
    actor_id: str
    actor_name: str
    at: datetime
    detail: str
    amount: Money | None
    ref: str | None
