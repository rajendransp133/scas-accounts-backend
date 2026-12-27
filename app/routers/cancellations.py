"""The cancel-with-approval surface: accounts staff file requests, the owner
lists and decides them. The direct cancel endpoints (receipts.py) are
owner-only; this is the only cancellation path accounts staff have."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.deps import AdminUser, CurrentUser, DbSession
from app.schemas.cancellations import (
    CancellationDecisionIn,
    CancellationRequestIn,
    CancellationRequestRow,
)
from app.schemas.common import Page, PageParams
from app.services import cancellations

router = APIRouter(tags=["cancellations"])


@router.post("/cancellation-requests", response_model=CancellationRequestRow, status_code=201)
def create_cancellation_request(
    body: CancellationRequestIn, db: DbSession, user: CurrentUser
):
    request = cancellations.create_request(
        db, body.kind, body.receipt_no, body.reason, user.id
    )
    return cancellations.request_row(db, request)


@router.get("/cancellation-requests", response_model=Page[CancellationRequestRow])
def list_cancellation_requests(
    db: DbSession,
    _: AdminUser,
    pp: Annotated[PageParams, Depends()],
    status: str | None = None,
    kind: str | None = None,
):
    """Owner only — the approvals inbox. The header bell reads `total` off
    `?status=pending&page_size=1`."""
    return cancellations.list_requests(db, pp, status=status, kind=kind)


@router.post("/cancellation-requests/{request_id}/approve", response_model=CancellationRequestRow)
def approve_cancellation_request(request_id: str, db: DbSession, user: AdminUser):
    request = cancellations.approve_request(db, request_id, user.id)
    return cancellations.request_row(db, request)


@router.post("/cancellation-requests/{request_id}/reject", response_model=CancellationRequestRow)
def reject_cancellation_request(
    request_id: str, body: CancellationDecisionIn, db: DbSession, user: AdminUser
):
    request = cancellations.reject_request(db, request_id, body.reason, user.id)
    return cancellations.request_row(db, request)
