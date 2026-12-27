"""The owner-defined "why" dropdowns (`reasons`).

Workflows take a `reason_id`, never free text, and write the label as it reads
*now* into the audit trail — so renaming or deactivating a reason later cannot
rewrite what was decided.
"""

from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.models import Reason


def require_reason(db: Session, reason_id: str, kind: str) -> Reason:
    reason = db.get(Reason, reason_id)
    if reason is None:
        raise ApiError("Unknown reason.", status_code=404)
    if reason.kind != kind:
        raise ApiError("That reason cannot be used here.")
    if not reason.active:
        raise ApiError(f"The reason '{reason.label}' is no longer in use.")
    return reason


def reason_text(reason: Reason, note: str | None = None) -> str:
    """The label snapshot, with the operator's optional note appended."""
    note = (note or "").strip()
    return f"{reason.label} — {note}" if note else reason.label
