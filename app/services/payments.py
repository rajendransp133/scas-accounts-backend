"""Money in, and money voided.

A receipt is the unit the student was handed: one receipt number may settle
several fee lines, which are stored as several rows sharing that number and a
single `paid_on`. They are cancelled together, as one receipt.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import (
    CancellationRequest,
    FeeLedger,
    FeeReceipt,
    MiscFeeAssignment,
    MiscFeeType,
    MiscReceipt,
    Student,
)
from app.services.audit import ledger_label, log_audit, rupee
from app.services.fees import ZERO, ledger_state
from app.services.lifecycle import reconcile_dropout_status
from app.services.sequences import next_fee_receipt_no, next_misc_receipt_no


def _normalise_upi(
    mode: str,
    upi_txn_time: datetime | None,
    upi_payee_name: str | None,
    upi_txn_id: str | None,
) -> str | None:
    """Validate the UPI fields for `mode`; return the normalised reference."""
    if mode != "upi":
        return None
    txn_id = (upi_txn_id or "").strip().upper() or None
    if upi_txn_time is None or not (upi_payee_name or "").strip() or txn_id is None:
        raise ApiError(
            "UPI payments require the transaction ID, transaction time and payee name."
        )
    return txn_id


def _guard_duplicate_upi_txn(db: Session, txn_id: str) -> None:
    """One UPI reference pays for one receipt. A cancelled receipt releases it.

    Fee receipts keep one row per line (all sharing the reference), so the DB
    cannot make them unique; instead a transaction-scoped advisory lock keyed on
    the reference serialises concurrent submissions, and the check runs under
    it. `uq_misc_receipts_upi_txn_id` backstops the misc side."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"upi:{txn_id}"})
    existing = db.execute(
        select(FeeReceipt.receipt_no)
        .where(FeeReceipt.upi_txn_id == txn_id, FeeReceipt.status == "active")
        .limit(1)
    ).scalar_one_or_none()
    if existing is None:
        existing = db.execute(
            select(MiscReceipt.receipt_no)
            .where(MiscReceipt.upi_txn_id == txn_id, MiscReceipt.status == "active")
            .limit(1)
        ).scalar_one_or_none()
    if existing is not None:
        raise ApiError(
            f"UPI transaction {txn_id} is already recorded on receipt {existing}.",
            status_code=409,
        )


def record_payment(
    db: Session,
    lines: list[dict],
    mode: str,
    actor_id: str,
    upi_txn_time: datetime | None = None,
    upi_payee_name: str | None = None,
    upi_txn_id: str | None = None,
) -> str:
    """Settle one or more fee lines under a single, server-minted receipt number.

    `paid_on` is stamped here, at save time: bills are always "now", never
    backdated. Each line is validated against its *live* balance from the view,
    so a stale UI cannot overpay a line someone else just settled.

    A `concession` on a line is a waiver granted at the moment of collection:
    it pulls `amount_due` down first (audited as `concession_granted`, same
    mechanic as a dropout waiver — there is no credit row), *then* the payment
    is validated against the newly-lowered balance.
    """
    if not lines:
        raise ApiError("A payment needs at least one fee line.")
    upi_txn_id = _normalise_upi(mode, upi_txn_time, upi_payee_name, upi_txn_id)
    if upi_txn_id is not None:
        _guard_duplicate_upi_txn(db, upi_txn_id)

    paid_on = datetime.now(UTC)
    receipt_no = next_fee_receipt_no(db)

    student_id: str | None = None
    seen: set[str] = set()

    for line in lines:
        ledger_id = line["ledger_id"]
        amount: Decimal = line["amount_paid"]
        concession: Decimal = line.get("concession") or ZERO

        if ledger_id in seen:
            raise ApiError("The same fee line appears twice in one payment.")
        seen.add(ledger_id)

        ledger = db.get(FeeLedger, ledger_id)
        if ledger is None:
            raise ApiError(f"Unknown fee line: {ledger_id}", status_code=404)
        if ledger.misc_assignment_id is not None:
            raise ApiError(
                f"{ledger_label(ledger)} is a misc due — collect it with a misc receipt, "
                "not a fee receipt."
            )
        if amount <= ZERO:
            raise ApiError("Payment amount must be positive.")
        if concession < ZERO:
            raise ApiError("Concession cannot be negative.")

        if concession > ZERO:
            state = ledger_state(db, ledger_id)
            balance = state.balance if state else ledger.amount_due
            if concession > balance:
                raise ApiError(
                    f"Concession exceeds the outstanding balance on {ledger.fee_type} "
                    f"({rupee(balance)} remaining)."
                )
            ledger.amount_due -= concession
            log_audit(
                db,
                action="concession_granted",
                actor_id=actor_id,
                student_id=ledger.student_id,
                amount=concession,
                ref=ledger.id,
                detail=f"Concession {rupee(concession)} — {ledger_label(ledger)}",
            )
            db.flush()  # the view must see the lowered amount_due before we re-read it

        state = ledger_state(db, ledger_id)
        balance = state.balance if state else ledger.amount_due
        if amount > balance:
            raise ApiError(
                f"Amount exceeds the outstanding balance on {ledger.fee_type} "
                f"({rupee(balance)} remaining)."
            )

        db.add(
            FeeReceipt(
                id=uid(),
                ledger_id=ledger_id,
                receipt_no=receipt_no,
                amount_paid=amount,
                paid_on=paid_on,
                mode=mode,
                upi_txn_time=upi_txn_time,
                upi_payee_name=upi_payee_name,
                upi_txn_id=upi_txn_id,
                status="active",
            )
        )
        student_id = ledger.student_id

    db.flush()  # the view must see these rows before we reconcile off it

    if student_id:
        reconcile_dropout_status(db, student_id)

    return receipt_no


def _supersede_pending_request(
    db: Session, kind: str, receipt_no: str, actor_id: str
) -> None:
    """An admin cancelling outright IS the approval of any pending cancellation
    request for that receipt — otherwise the request dangles forever, inflating
    the owner's approvals badge, and a later approve would 409 confusingly
    against an already-cancelled receipt. (Lives here, on the model, so
    services/cancellations.py can import payments without a cycle.)"""
    pending = db.execute(
        select(CancellationRequest).where(
            CancellationRequest.kind == kind,
            CancellationRequest.receipt_no == receipt_no,
            CancellationRequest.status == "pending",
        )
    ).scalar_one_or_none()
    if pending is not None and pending.decided_by is None:
        pending.status = "approved"
        pending.decided_by = actor_id
        pending.decided_at = datetime.now(UTC)


def cancel_fee_receipt(db: Session, receipt_no: str, reason: str, actor_id: str) -> None:
    """Soft-cancel — every line sharing the receipt number is voided together,
    since the receipt is the unit the student was handed. Nothing is deleted."""
    rows = db.execute(
        select(FeeReceipt).where(FeeReceipt.receipt_no == receipt_no)
    ).scalars().all()

    if not rows:
        raise ApiError(f"Receipt {receipt_no} not found.", status_code=404)
    if all(r.status == "cancelled" for r in rows):
        raise ApiError(f"Receipt {receipt_no} is already cancelled.")

    total = ZERO
    for r in rows:
        r.status = "cancelled"
        r.cancelled_reason = reason
        r.cancelled_by = actor_id
        total += r.amount_paid

    ledger = db.get(FeeLedger, rows[0].ledger_id)
    student_id = ledger.student_id if ledger else None

    log_audit(
        db,
        action="fee_receipt_cancelled",
        actor_id=actor_id,
        student_id=student_id,
        amount=total,
        ref=receipt_no,
        detail=f"Cancelled receipt {receipt_no} ({rupee(total)}) — {reason}",
    )
    _supersede_pending_request(db, "fee", receipt_no, actor_id)
    db.flush()  # the voided rows must be visible before the balance is recomputed

    if student_id:
        reconcile_dropout_status(db, student_id)


def create_misc_receipt(
    db: Session,
    student_id: str,
    misc_fee_type_code: str | None,
    amount: Decimal,
    mode: str,
    actor_id: str,
    concession: Decimal = ZERO,
    upi_txn_time: datetime | None = None,
    upi_payee_name: str | None = None,
    upi_txn_id: str | None = None,
    *,
    ledger_id: str | None = None,
) -> MiscReceipt:
    """A misc collection, in one of two shapes.

    **Ad-hoc** (`ledger_id` None) — a fine, an ID reissue. No ledger line, so it
    is kept out of the student's Due/Paid/Balance, which would otherwise read
    Paid > Due. A concession is simply subtracted from what is charged:
    `amount` is the *net* collected, `concession` is kept for the printout and
    the audit trail.

    **Settling a misc due** (`ledger_id` set) — pays a bulk-assigned misc ledger
    line; `v_fee_status` counts it against that line. This is the *only* way a
    misc due is collected (`record_payment` refuses them). It follows the fee
    receipt rules: a concession lowers the line's `amount_due` first (audited
    `concession_granted`), then `0 < amount <= live balance` is validated
    against the view inside the transaction. The purpose comes from the due's
    assignment, not from the request.

    Either way `fee_label` is a display snapshot taken at collection time, so a
    later label edit never rewrites printed history.
    """
    student = db.get(Student, student_id)
    if student is None:
        raise ApiError("Student not found.", status_code=404)
    if concession < ZERO:
        raise ApiError("Concession cannot be negative.")

    ledger: FeeLedger | None = None
    if ledger_id is not None:
        # Row lock: two cashiers settling the same due serialise here, so the
        # balance check below cannot pass twice for the same money.
        ledger = db.execute(
            select(FeeLedger).where(FeeLedger.id == ledger_id).with_for_update()
        ).scalar_one_or_none()
        if ledger is None or ledger.student_id != student_id:
            raise ApiError("Unknown misc due for this student.", status_code=404)
        if ledger.misc_assignment_id is None:
            raise ApiError(
                "That line is a regular fee — collect it with a fee receipt."
            )
        assignment = db.get(MiscFeeAssignment, ledger.misc_assignment_id)
        misc_fee_type_code = assignment.misc_fee_type_code
        fee_label = assignment.fee_label
    else:
        if not misc_fee_type_code:
            raise ApiError("Pick a misc fee type.")
        fee_type = db.get(MiscFeeType, misc_fee_type_code)
        if fee_type is None:
            raise ApiError("Unknown misc fee type.", status_code=404)
        fee_label = fee_type.label
        if concession >= amount:
            raise ApiError("Concession cannot be greater than or equal to the charge.")

    upi_txn_id = _normalise_upi(mode, upi_txn_time, upi_payee_name, upi_txn_id)
    if upi_txn_id is not None:
        _guard_duplicate_upi_txn(db, upi_txn_id)

    if ledger is not None:
        if concession > ZERO:
            state = ledger_state(db, ledger.id)
            if concession > state.balance:
                raise ApiError(
                    f"Concession exceeds the outstanding balance on {fee_label} "
                    f"({rupee(state.balance)} remaining)."
                )
            ledger.amount_due -= concession
            db.flush()  # the view must see the lowered amount_due before we re-read it
        state = ledger_state(db, ledger.id)
        if amount > state.balance:
            raise ApiError(
                f"Amount exceeds the outstanding balance on {fee_label} "
                f"({rupee(state.balance)} remaining)."
            )

    receipt = MiscReceipt(
        id=uid(),
        student_id=student_id,
        ledger_id=ledger.id if ledger is not None else None,
        fee_label=fee_label,
        misc_fee_type_code=misc_fee_type_code,
        amount=amount,
        concession=concession,
        receipt_no=next_misc_receipt_no(db),
        paid_on=datetime.now(UTC),
        mode=mode,
        upi_txn_time=upi_txn_time,
        upi_payee_name=upi_payee_name,
        upi_txn_id=upi_txn_id,
        status="active",
    )
    db.add(receipt)
    db.flush()

    if concession > ZERO:
        log_audit(
            db,
            action="concession_granted",
            actor_id=actor_id,
            student_id=student_id,
            amount=concession,
            ref=receipt.receipt_no,
            detail=f"Concession {rupee(concession)} — {fee_label} (misc receipt)",
        )
        db.flush()

    if ledger is not None:
        # Settling a misc due can clear a dropout's last outstanding balance.
        reconcile_dropout_status(db, student_id)

    return receipt


def cancel_misc_receipt(db: Session, receipt_id: str, reason: str, actor_id: str) -> MiscReceipt:
    """Soft-cancel. An ad-hoc receipt has no ledger line, so voiding it changes
    nobody's balance; one that settled a misc due reopens that due (the view
    stops counting it), so the student's dropout status is re-reconciled."""
    receipt = db.get(MiscReceipt, receipt_id)
    if receipt is None:
        raise ApiError("Misc receipt not found.", status_code=404)
    if receipt.status == "cancelled":
        raise ApiError("This receipt is already cancelled.")

    receipt.status = "cancelled"
    receipt.cancelled_reason = reason
    receipt.cancelled_by = actor_id

    log_audit(
        db,
        action="misc_receipt_cancelled",
        actor_id=actor_id,
        student_id=receipt.student_id,
        amount=receipt.amount,
        ref=receipt.receipt_no,
        detail=f"Cancelled misc receipt {receipt.receipt_no} ({rupee(receipt.amount)}) — {reason}",
    )
    _supersede_pending_request(db, "misc", receipt.receipt_no, actor_id)
    db.flush()
    if receipt.ledger_id is not None:
        reconcile_dropout_status(db, receipt.student_id)
    return receipt
