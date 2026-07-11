"""Money in, and money voided.

A receipt is the unit the student was handed: one receipt number may settle
several fee lines, which are stored as several rows sharing that number and a
single `paid_on`. They are cancelled together, as one receipt.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.core.ids import uid
from app.models import FeeLedger, FeeReceipt, MiscReceipt, Student
from app.services.audit import ledger_label, log_audit, rupee
from app.services.fees import ZERO, ledger_state
from app.services.lifecycle import reconcile_dropout_status
from app.services.sequences import next_fee_receipt_no, next_misc_receipt_no


def record_payment(db: Session, lines: list[dict], mode: str, actor_id: str) -> str:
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
                status="active",
            )
        )
        student_id = ledger.student_id

    db.flush()  # the view must see these rows before we reconcile off it

    if student_id:
        reconcile_dropout_status(db, student_id)

    return receipt_no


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
    db.flush()  # the voided rows must be visible before the balance is recomputed

    if student_id:
        reconcile_dropout_status(db, student_id)


def create_misc_receipt(
    db: Session,
    student_id: str,
    fee_label: str,
    amount: Decimal,
    mode: str,
    actor_id: str,
    concession: Decimal = ZERO,
) -> MiscReceipt:
    """An ad-hoc charge with no ledger line — a fine, an ID reissue. Deliberately
    kept out of the student's Due/Paid/Balance, which would otherwise read
    Paid > Due.

    A misc receipt has no `amount_due` to pull down, so a concession here is
    simply subtracted from what is charged; `amount` is always the *net*
    figure actually collected, and `concession` is kept alongside it purely
    for the printed receipt and the audit trail.
    """
    student = db.get(Student, student_id)
    if student is None:
        raise ApiError("Student not found.", status_code=404)
    if concession < ZERO:
        raise ApiError("Concession cannot be negative.")
    if concession >= amount:
        raise ApiError("Concession cannot be greater than or equal to the charge.")

    receipt = MiscReceipt(
        id=uid(),
        student_id=student_id,
        fee_label=fee_label,
        amount=amount,
        concession=concession,
        receipt_no=next_misc_receipt_no(db),
        paid_on=datetime.now(UTC),
        mode=mode,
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

    return receipt


def cancel_misc_receipt(db: Session, receipt_id: str, reason: str, actor_id: str) -> MiscReceipt:
    """Soft-cancel. No reconcile: a misc receipt has no ledger line, so voiding
    it cannot change anybody's outstanding balance."""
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
    db.flush()
    return receipt
