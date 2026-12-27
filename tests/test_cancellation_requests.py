"""The cancel-with-approval workflow: accounts staff can no longer void a
receipt outright — they file a request, and the owner approves (which runs the
real cancel) or rejects it. Admin direct-cancels auto-approve any pending
request for the same receipt."""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def enrolled(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    return {
        "id": student["id"],
        "ledgers": {l["fee_type"]: l["id"] for l in detail["ledgers"]},
    }


@pytest.fixture
def clerk(admin: TestClient) -> dict:
    """Auth headers for a second, accounts-role login. The shared-client
    admin/accounts fixtures overwrite each other's headers, so cross-role tests
    pass these per request instead."""
    admin.post(
        "/users",
        json={
            "username": "clerk2",
            "password": "pw12345",
            "name": "Second Clerk",
            "role": "accounts",
            "active": True,
        },
    )
    res = admin.post("/auth/login", json={"username": "clerk2", "password": "pw12345"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def _pay(admin: TestClient, ledger_id: str, amount: int) -> str:
    res = admin.post(
        "/payments",
        json={"lines": [{"ledger_id": ledger_id, "amount_paid": amount}], "mode": "cash"},
    )
    assert res.status_code == 201, res.text
    return res.json()["receipt_no"]


def test_accounts_staff_cannot_cancel_directly(admin: TestClient, enrolled, clerk):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)

    res = admin.post(
        f"/receipts/{receipt_no}/cancel", json={"reason": "Oops"}, headers=clerk
    )
    assert res.status_code == 403

    # And the misc twin is equally closed.
    misc = admin.post(
        "/misc-receipts",
        json={"student_id": enrolled["id"], "misc_fee_type_code": "fine", "amount": 100, "mode": "cash"},
    ).json()
    res = admin.post(
        f"/misc-receipts/{misc['id']}/cancel", json={"reason": "Oops"}, headers=clerk
    )
    assert res.status_code == 403


def test_a_request_leaves_the_receipt_active_and_flags_it(
    admin: TestClient, enrolled, clerk
):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)

    res = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Wrong student"},
        headers=clerk,
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "pending"
    assert body["requested_by_name"] == "Second Clerk"
    assert body["amount"] == 5000
    assert body["student_id"] == enrolled["id"]

    # Nothing moved: the receipt is still active, the balance unchanged.
    row = admin.get("/receipts").json()["items"][0]
    assert row["status"] == "active"
    assert row["cancel_requested"] is True
    assert admin.get(f"/students/{enrolled['id']}").json()["total_paid"] == 5000

    audit = admin.get("/audit-log").json()["items"]
    requested = next(a for a in audit if a["action"] == "cancellation_requested")
    assert requested["ref"] == receipt_no
    assert requested["amount"] == 5000


def test_a_second_pending_request_conflicts(admin: TestClient, enrolled, clerk):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    payload = {"kind": "fee", "receipt_no": receipt_no, "reason": "Dup check"}

    assert admin.post("/cancellation-requests", json=payload, headers=clerk).status_code == 201
    res = admin.post("/cancellation-requests", json=payload, headers=clerk)
    assert res.status_code == 409
    assert "already pending" in res.json()["detail"]


def test_a_request_for_a_cancelled_or_unknown_receipt_fails(
    admin: TestClient, enrolled, clerk
):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    admin.post(f"/receipts/{receipt_no}/cancel", json={"reason": "Voided"})

    res = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Late"},
        headers=clerk,
    )
    assert res.status_code == 409

    res = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": "RC-2099-9999", "reason": "Ghost"},
        headers=clerk,
    )
    assert res.status_code == 404


def test_approving_a_request_cancels_the_receipt(admin: TestClient, enrolled, clerk):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    request = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Wrong student"},
        headers=clerk,
    ).json()

    res = admin.post(f"/cancellation-requests/{request['id']}/approve")
    assert res.status_code == 200, res.text
    decided = res.json()
    assert decided["status"] == "approved"
    assert decided["decided_by_name"] == "Owner"

    # The receipt is voided as one unit and the balance restored off the view.
    row = admin.get("/receipts").json()["items"][0]
    assert row["status"] == "cancelled"
    assert row["cancel_requested"] is False  # no longer pending
    detail = admin.get(f"/students/{enrolled['id']}").json()
    assert detail["total_paid"] == 0
    assert detail["balance"] == 60000

    # The cancel itself is audited with the ADMIN as actor.
    audit = admin.get("/audit-log").json()["items"]
    cancelled = next(a for a in audit if a["action"] == "fee_receipt_cancelled")
    assert cancelled["actor_name"] == "Owner"


def test_rejecting_a_request_leaves_the_receipt_alone(admin: TestClient, enrolled, clerk):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    request = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Second thoughts"},
        headers=clerk,
    ).json()

    res = admin.post(
        f"/cancellation-requests/{request['id']}/reject",
        json={"reason": "The payment was correct"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "rejected"
    assert res.json()["decline_reason"] == "The payment was correct"

    row = admin.get("/receipts").json()["items"][0]
    assert row["status"] == "active"
    assert row["cancel_requested"] is False  # flag clears with the decision
    assert admin.get(f"/students/{enrolled['id']}").json()["total_paid"] == 5000

    audit = admin.get("/audit-log").json()["items"]
    assert any(a["action"] == "cancellation_rejected" for a in audit)

    # And a fresh request may now be filed — the old one no longer blocks.
    res = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Really though"},
        headers=clerk,
    )
    assert res.status_code == 201


def test_a_decided_request_cannot_be_decided_again(admin: TestClient, enrolled, clerk):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    request = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Once"},
        headers=clerk,
    ).json()
    admin.post(f"/cancellation-requests/{request['id']}/approve")

    assert admin.post(f"/cancellation-requests/{request['id']}/approve").status_code == 409
    assert (
        admin.post(
            f"/cancellation-requests/{request['id']}/reject", json={"reason": "Too late"}
        ).status_code
        == 409
    )
    assert admin.post("/cancellation-requests/nope/approve").status_code == 404


def test_the_misc_request_flow_end_to_end(admin: TestClient, enrolled, clerk):
    misc = admin.post(
        "/misc-receipts",
        json={"student_id": enrolled["id"], "misc_fee_type_code": "fine", "amount": 300, "mode": "cash"},
    ).json()

    request = admin.post(
        "/cancellation-requests",
        json={"kind": "misc", "receipt_no": misc["receipt_no"], "reason": "Waived after all"},
        headers=clerk,
    ).json()
    assert request["amount"] == 300
    assert admin.get("/misc-receipts").json()["items"][0]["cancel_requested"] is True

    admin.post(f"/cancellation-requests/{request['id']}/approve")

    row = admin.get("/misc-receipts").json()["items"][0]
    assert row["status"] == "cancelled"
    assert admin.get("/reports/collections").json()["total"] == 0


def test_an_admin_direct_cancel_supersedes_the_pending_request(
    admin: TestClient, enrolled, clerk
):
    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    request = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Please void"},
        headers=clerk,
    ).json()

    # The owner just cancels it outright — that IS the approval.
    assert admin.post(f"/receipts/{receipt_no}/cancel", json={"reason": "Agreed"}).status_code == 204

    decided = admin.get("/cancellation-requests?status=approved").json()["items"]
    assert [r["id"] for r in decided] == [request["id"]]
    assert decided[0]["decided_by_name"] == "Owner"
    assert admin.get("/cancellation-requests?status=pending").json()["total"] == 0


def test_only_the_owner_reads_and_decides_requests(admin: TestClient, enrolled, clerk):
    assert admin.get("/cancellation-requests", headers=clerk).status_code == 403

    receipt_no = _pay(admin, enrolled["ledgers"]["admission"], 5000)
    request = admin.post(
        "/cancellation-requests",
        json={"kind": "fee", "receipt_no": receipt_no, "reason": "Try"},
        headers=clerk,
    ).json()
    assert (
        admin.post(
            f"/cancellation-requests/{request['id']}/approve", headers=clerk
        ).status_code
        == 403
    )
