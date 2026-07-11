from datetime import datetime

from pydantic import BaseModel

from app.schemas.common import Money
from app.schemas.students import GroupedReceipt


class Dashboard(BaseModel):
    total_students: int
    active_students: int
    provisional_students: int
    total_collected: Money
    outstanding_dues: Money
    dropouts_with_dues: int
    recent_receipts: list[GroupedReceipt]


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


class Progress(BaseModel):
    total_students: int
    active_students: int
    total_collected: Money
    outstanding_dues: Money
    collection_rate: float  # percent of everything charged that has been collected

    monthly_collections: list[MonthPoint]
    fee_status_split: list[NamedCount]  # unpaid / partial / paid ledger-line counts
    by_department: list[DeptCollection]
    by_student_status: list[NamedCount]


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
