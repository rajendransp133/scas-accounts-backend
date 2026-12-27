"""The cancel-with-approval workflow.

Admins cancel receipts directly (services/payments.py — their direct cancel
auto-approves any pending request for the same receipt). Accounts staff cannot:
they file a CancellationRequest here, and the owner approves (which runs the
very same cancel service) or rejects it. The request row doubles as the
approval record.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import (
    CancellationRequest,
    FeeLedger,
    FeeReceipt,
    MiscReceipt,
    Student,
    User,
)
from app.schemas.common import PageParams, page_of
from app.services import payments
from app.services.audit import log_audit, rupee
from app.services.fees import ZERO


def _resolve_receipt(db: Session, kind: str, receipt_no: str) -> tuple[str, Decimal]:
    """The receipt's (student_id, active total) — 404 if it doesn't exist,
    409 if there is nothing left to cancel."""
    if kind == "fee":
        rows = db.execute(
            select(FeeReceipt).where(FeeReceipt.receipt_no == receipt_no)
        ).scalars().all()
        if not rows:
            raise ApiError(f"Receipt {receipt_no} not found.", status_code=404)
        if all(r.status == "cancelled" for r in rows):
            raise ApiError(f"Receipt {receipt_no} is already cancelled.", status_code=409)
        total = sum((r.amount_paid for r in rows if r.status == "active"), ZERO)
        ledger = db.get(FeeLedger, rows[0].ledger_id)
        return ledger.student_id, total

    receipt = db.execute(
        select(MiscReceipt).where(MiscReceipt.receipt_no == receipt_no)
    ).scalar_one_or_none()
    if receipt is None:
        raise ApiError(f"Receipt {receipt_no} not found.", status_code=404)
    if receipt.status == "cancelled":
        raise ApiError(f"Receipt {receipt_no} is already cancelled.", status_code=409)
    return receipt.student_id, receipt.amount


def create_request(
    db: Session, kind: str, receipt_no: str, reason: str, actor_id: str
) -> CancellationRequest:
    student_id, total = _resolve_receipt(db, kind, receipt_no)

    # Friendly guard before the DB backstop (the partial unique index
    # uq_cancellation_pending) would raise on flush.
    pending = db.execute(
        select(CancellationRequest).where(
            CancellationRequest.kind == kind,
            CancellationRequest.receipt_no == receipt_no,
            CancellationRequest.status == "pending",
        )
    ).scalar_one_or_none()
    if pending is not None:
        raise ApiError(
            f"A cancellation request for {receipt_no} is already pending.",
            status_code=409,
        )

    request = CancellationRequest(
        id=uid(),
        kind=kind,
        receipt_no=receipt_no,
        reason=reason,
        status="pending",
        requested_by=actor_id,
        requested_at=datetime.now(UTC),
    )
    db.add(request)
    log_audit(
        db,
        action="cancellation_requested",
        actor_id=actor_id,
        student_id=student_id,
        amount=total,
        ref=receipt_no,
        detail=f"Requested cancellation of {receipt_no} ({rupee(total)}) — {reason}",
    )
    db.flush()
    return request


def _load_pending(db: Session, request_id: str) -> CancellationRequest:
    """Lock the request row — two admins deciding at once must serialise, and
    the loser must see a clean 409, not a double cancellation."""
    request = db.execute(
        select(CancellationRequest)
        .where(CancellationRequest.id == request_id)
        .with_for_update()
    ).scalar_one_or_none()
    if request is None:
        raise ApiError("Cancellation request not found.", status_code=404)
    if request.status != "pending":
        raise ApiError(
            f"This request was already {request.status}.", status_code=409
        )
    return request


def approve_request(db: Session, request_id: str, actor_id: str) -> CancellationRequest:
    """Approving IS cancelling: the existing cancel services do the soft-cancel,
    the audit row (with the admin as actor) and the dropout reconcile. The
    request row records the decision."""
    request = _load_pending(db, request_id)

    if request.kind == "fee":
        payments.cancel_fee_receipt(db, request.receipt_no, request.reason, actor_id)
    else:
        receipt = db.execute(
            select(MiscReceipt).where(MiscReceipt.receipt_no == request.receipt_no)
        ).scalar_one_or_none()
        if receipt is None:
            raise ApiError(f"Receipt {request.receipt_no} not found.", status_code=404)
        payments.cancel_misc_receipt(db, receipt.id, request.reason, actor_id)

    # The cancel service's supersede hook may have already stamped this row —
    # stamping it again with the same decision is harmless and keeps this
    # correct even if the hook's query missed the locked row.
    request.status = "approved"
    request.decided_by = actor_id
    request.decided_at = datetime.now(UTC)
    db.flush()
    return request


def reject_request(
    db: Session, request_id: str, reason: str, actor_id: str
) -> CancellationRequest:
    request = _load_pending(db, request_id)

    student_id, total = _resolve_receipt(db, request.kind, request.receipt_no)

    request.status = "rejected"
    request.decided_by = actor_id
    request.decided_at = datetime.now(UTC)
    request.decline_reason = reason
    log_audit(
        db,
        action="cancellation_rejected",
        actor_id=actor_id,
        student_id=student_id,
        amount=total,
        ref=request.receipt_no,
        detail=f"Rejected cancellation of {request.receipt_no} — {reason}",
    )
    db.flush()
    return request


def list_requests(
    db: Session,
    pp: PageParams,
    *,
    status: str | None = None,
    kind: str | None = None,
) -> dict:
    """The approvals table: newest first, with requester/decider names and the
    receipt's student + amount joined on."""
    requester = aliased(User)
    decider = aliased(User)
    stmt = (
        select(CancellationRequest, requester.name, decider.name)
        .join(requester, CancellationRequest.requested_by == requester.id)
        .outerjoin(decider, CancellationRequest.decided_by == decider.id)
        .order_by(CancellationRequest.requested_at.desc())
    )
    if status:
        stmt = stmt.where(CancellationRequest.status == status)
    if kind:
        stmt = stmt.where(CancellationRequest.kind == kind)

    total = db.execute(
        select(func.count()).select_from(stmt.order_by(None).subquery())
    ).scalar_one()
    rows = db.execute(stmt.offset(pp.offset).limit(pp.page_size)).all()

    items = [
        _request_row(db, request, requested_by_name, decided_by_name)
        for request, requested_by_name, decided_by_name in rows
    ]
    return page_of(items, total, pp)


def request_row(db: Session, request: CancellationRequest) -> dict:
    """One request shaped for the API — used by the create/approve/reject
    responses so the client sees the same shape the list returns."""
    requester = db.get(User, request.requested_by)
    decider = db.get(User, request.decided_by) if request.decided_by else None
    return _request_row(
        db, request, requester.name if requester else "—", decider.name if decider else None
    )


def _request_row(
    db: Session,
    request: CancellationRequest,
    requested_by_name: str,
    decided_by_name: str | None,
) -> dict:
    student, amount = _receipt_context(db, request.kind, request.receipt_no)
    return {
        "id": request.id,
        "kind": request.kind,
        "receipt_no": request.receipt_no,
        "reason": request.reason,
        "status": request.status,
        "requested_by": request.requested_by,
        "requested_by_name": requested_by_name,
        "requested_at": request.requested_at,
        "decided_by": request.decided_by,
        "decided_by_name": decided_by_name,
        "decided_at": request.decided_at,
        "decline_reason": request.decline_reason,
        "student_id": student.id if student else "",
        "student_name": student.name if student else "—",
        "student_ref": (student.roll_no or student.application_no) if student else "—",
        "amount": amount,
    }


def _receipt_context(
    db: Session, kind: str, receipt_no: str
) -> tuple[Student | None, Decimal]:
    """The receipt's student and its full amount — cancelled rows included, so
    an approved (= cancelled) request still shows what was voided."""
    if kind == "fee":
        row = db.execute(
            select(Student, func.coalesce(func.sum(FeeReceipt.amount_paid), 0))
            .select_from(FeeReceipt)
            .join(FeeLedger, FeeReceipt.ledger_id == FeeLedger.id)
            .join(Student, FeeLedger.student_id == Student.id)
            .where(FeeReceipt.receipt_no == receipt_no)
            .group_by(Student.id)
        ).one_or_none()
        return (row[0], row[1]) if row else (None, ZERO)

    row = db.execute(
        select(Student, MiscReceipt.amount)
        .select_from(MiscReceipt)
        .join(Student, MiscReceipt.student_id == Student.id)
        .where(MiscReceipt.receipt_no == receipt_no)
    ).one_or_none()
    return (row[0], row[1]) if row else (None, ZERO)
