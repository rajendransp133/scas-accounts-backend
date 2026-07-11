from fastapi import APIRouter

from app.core.deps import CurrentUser, DbSession
from app.schemas.receipts import (
    CancelRequest,
    FeeReceiptDoc,
    MiscReceiptRequest,
    PaymentResult,
    RecordPaymentRequest,
)
from app.schemas.students import GroupedReceipt, MiscReceiptRow
from app.services import payments, queries

router = APIRouter(tags=["receipts"])


@router.get("/receipts", response_model=list[GroupedReceipt])
def list_receipts(db: DbSession, _: CurrentUser, search: str | None = None):
    return queries.list_receipts(db, search=search)


@router.post("/payments", response_model=PaymentResult, status_code=201)
def record_payment(body: RecordPaymentRequest, db: DbSession, user: CurrentUser):
    """The receipt number is minted here, not by the client — so the response
    carries it back for the UI to display and print."""
    receipt_no = payments.record_payment(
        db,
        [line.model_dump() for line in body.lines],
        body.mode,
        user.id,
    )
    receipt = next(
        r for r in queries.list_receipts(db) if r["receipt_no"] == receipt_no
    )
    return PaymentResult(receipt_no=receipt_no, receipt=GroupedReceipt(**receipt))


@router.get("/receipts/{receipt_no}/document", response_model=FeeReceiptDoc)
def receipt_document(receipt_no: str, db: DbSession, _: CurrentUser):
    return queries.receipt_document(db, receipt_no)


@router.post("/receipts/{receipt_no}/cancel", status_code=204)
def cancel_receipt(
    receipt_no: str, body: CancelRequest, db: DbSession, user: CurrentUser
) -> None:
    payments.cancel_fee_receipt(db, receipt_no, body.reason, user.id)


@router.get("/misc-receipts", response_model=list[MiscReceiptRow])
def list_misc_receipts(db: DbSession, _: CurrentUser, search: str | None = None):
    return queries.list_misc_receipts(db, search=search)


@router.post("/misc-receipts", response_model=MiscReceiptRow, status_code=201)
def create_misc_receipt(body: MiscReceiptRequest, db: DbSession, user: CurrentUser):
    """Returns the receipt with the student joined on — the client prints it
    straight from the response, and only the server knows the receipt number."""
    receipt = payments.create_misc_receipt(
        db, body.student_id, body.fee_label, body.amount, body.mode, user.id, body.concession
    )
    return queries.misc_receipt_row(db, receipt.id)


@router.post("/misc-receipts/{receipt_id}/cancel", response_model=MiscReceiptRow)
def cancel_misc_receipt(
    receipt_id: str, body: CancelRequest, db: DbSession, user: CurrentUser
):
    payments.cancel_misc_receipt(db, receipt_id, body.reason, user.id)
    return queries.misc_receipt_row(db, receipt_id)
