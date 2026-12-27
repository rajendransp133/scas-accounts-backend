"""Append-only trail of who decided what — including the money-moving decisions
(waivers, receipt cancellations) that never touch a student's status.

`detail` is rendered at write time on purpose: the log must still read the same
after the fee labels or amounts underneath it are edited.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.ids import uid
from app.models import AuditLog, FeeLedger

FEE_TYPE_LABELS = {
    "admission": "Admission",
    "tuition": "Tuition",
    "lab": "Lab",
    "exam": "Exam",
    "library": "Library",
    "hostel": "Hostel",
    "transport": "Transport",
    "dropout_processing": "Dropout Processing",
    "misc": "Miscellaneous",
}


def fee_type_label(code: str) -> str:
    """A human label for a fee type code. Fee types are now a Masters-editable
    table (`fee_types`), so this is a best-effort default for the built-ins —
    it exists so audit text and the day-book never crash on a custom code that
    was not one of the originals; a real label lookup is `GET /fee-types`."""
    known = FEE_TYPE_LABELS.get(code)
    return known if known is not None else code.replace("_", " ").title()


def rupee(amount: Decimal) -> str:
    """Indian-numbered rupee string for audit details: ₹1,50,000."""
    whole = int(amount)
    s = str(abs(whole))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join([*parts, tail])
    return f"₹{'-' if whole < 0 else ''}{s}"


def ledger_label(ledger: FeeLedger) -> str:
    """How a ledger line reads in an audit entry: "Tuition, Sem 3" / "Admission"."""
    label = fee_type_label(ledger.fee_type)
    if ledger.semester_number is not None:
        return f"{label}, Sem {ledger.semester_number}"
    return label


def log_audit(
    db: Session,
    *,
    action: str,
    actor_id: str,
    detail: str,
    student_id: str | None = None,
    amount: Decimal | None = None,
    ref: str | None = None,
) -> AuditLog:
    row = AuditLog(
        id=uid(),
        action=action,
        student_id=student_id,
        actor_id=actor_id,
        at=datetime.now(UTC),
        detail=detail,
        amount=amount,
        ref=ref,
    )
    db.add(row)
    return row
