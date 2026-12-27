from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.schemas.common import Page, PageParams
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


@router.get("/receipts", response_model=Page[GroupedReceipt])
def list_receipts(
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    search: str | None = None,
):
    return queries.list_receipts(db, pp, search=search)


@router.post("/payments", response_model=PaymentResult, status_code=201)
def record_payment(body: RecordPaymentRequest, db: DbSession, user: CurrentUser):
    """The receipt number is minted here, not by the client — so the response
    carries it back for the UI to display and print."""
    receipt_no = payments.record_payment(
        db,
        [line.model_dump() for line in body.lines],
        body.mode,
        user.id,
        body.upi_txn_time,
        body.upi_payee_name,
        body.upi_txn_id,
    )
    receipt = queries.receipt_group(db, receipt_no)
    return PaymentResult(receipt_no=receipt_no, receipt=GroupedReceipt(**receipt))


@router.get("/receipts/{receipt_no}/document", response_model=FeeReceiptDoc)
def receipt_document(receipt_no: str, db: DbSession, _: CurrentUser):
    return queries.receipt_document(db, receipt_no)


@router.post("/receipts/{receipt_no}/cancel", status_code=204)
def cancel_receipt(
    receipt_no: str, body: CancelRequest, db: DbSession, user: AdminUser
) -> None:
    """Owner only — accounts staff file a cancellation request instead
    (POST /cancellation-requests) and the owner approves it."""
    payments.cancel_fee_receipt(db, receipt_no, body.reason, user.id)


@router.get("/misc-receipts", response_model=Page[MiscReceiptRow])
def list_misc_receipts(
    db: DbSession,
    _: CurrentUser,
    pp: Annotated[PageParams, Depends()],
    search: str | None = None,
    misc_fee_type_code: str | None = None,
):
    return queries.list_misc_receipts(
        db, pp, search=search, misc_fee_type_code=misc_fee_type_code
    )


@router.get("/misc-receipts/{receipt_id}/document", response_model=MiscReceiptRow)
def misc_receipt_document(receipt_id: str, db: DbSession, _: CurrentUser):
    """One misc receipt with its student joined on — what the collection-detail
    page fetches to print/download without downloading the whole list."""
    return queries.misc_receipt_row(db, receipt_id)


@router.post("/misc-receipts", response_model=MiscReceiptRow, status_code=201)
def create_misc_receipt(body: MiscReceiptRequest, db: DbSession, user: CurrentUser):
    """Returns the receipt with the student joined on — the client prints it
    straight from the response, and only the server knows the receipt number."""
    receipt = payments.create_misc_receipt(
        db,
        body.student_id,
        body.misc_fee_type_code,
        body.amount,
        body.mode,
        user.id,
        body.concession,
        body.upi_txn_time,
        body.upi_payee_name,
        body.upi_txn_id,
        ledger_id=body.ledger_id,
    )
    return queries.misc_receipt_row(db, receipt.id)


@router.post("/misc-receipts/{receipt_id}/cancel", response_model=MiscReceiptRow)
def cancel_misc_receipt(
    receipt_id: str, body: CancelRequest, db: DbSession, user: AdminUser
):
    """Owner only — accounts staff file a cancellation request instead."""
    payments.cancel_misc_receipt(db, receipt_id, body.reason, user.id)
    return queries.misc_receipt_row(db, receipt_id)
