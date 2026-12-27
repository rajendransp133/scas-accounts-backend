from datetime import UTC, datetime
from itertools import count

import pytest
from fastapi.testclient import TestClient

# Merge into a payment/misc-receipt payload whenever mode="upi" — both fields
# are mandatory for that mode (services/payments.py).
_UTR = count(1)


def upi_fields() -> dict:
    """A fresh UPI payload each call — the transaction ID is unique per receipt."""
    return {
        "upi_txn_time": datetime.now(UTC).isoformat(),
        "upi_payee_name": "Ramesh Kumar",
        "upi_txn_id": f"UTR{next(_UTR):09d}",
    }


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """A confirmed student with the full sem-1 ladder: admission 5,000 +
    tuition 50,000 + lab 5,000 = 60,000 due."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    return {
        "id": student["id"],
        "batch_id": student["batch_id"],
        "ledgers": {l["fee_type"]: l["id"] for l in detail["ledgers"]},
    }


def test_payment_status_is_derived_not_stored(admin: TestClient, enrolled):
    """unpaid → partial → paid, computed from the receipts each time."""
    tuition = enrolled["ledgers"]["tuition"]

    def status():
        detail = admin.get(f"/students/{enrolled['id']}").json()
        return next(l for l in detail["ledgers"] if l["id"] == tuition)

    assert status()["payment_status"] == "unpaid"

    admin.post(
        "/payments", json={"lines": [{"ledger_id": tuition, "amount_paid": 20000}], "mode": "cash"}
    )
    row = status()
    assert row["payment_status"] == "partial"
    assert row["amount_paid"] == 20000
    assert row["balance"] == 30000

    admin.post(
        "/payments",
        json={"lines": [{"ledger_id": tuition, "amount_paid": 30000}], "mode": "upi", **upi_fields()},
    )
    row = status()
    assert row["payment_status"] == "paid"
    assert row["balance"] == 0


def test_the_server_mints_the_receipt_number(admin: TestClient, enrolled):
    res = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    assert res.status_code == 201
    body = res.json()
    assert body["receipt_no"].startswith("RC-")
    assert body["receipt"]["receipt_no"] == body["receipt_no"]


def test_receipt_numbers_are_sequential(admin: TestClient, enrolled):
    first = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 1000}],
            "mode": "cash",
        },
    ).json()["receipt_no"]
    second = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 1000}],
            "mode": "cash",
        },
    ).json()["receipt_no"]

    assert first.endswith("-0001")
    assert second.endswith("-0002")


def test_one_receipt_can_settle_several_lines_under_one_number(admin: TestClient, enrolled):
    res = admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000},
                {"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 50000},
                {"ledger_id": enrolled["ledgers"]["lab"], "amount_paid": 5000},
            ],
            "mode": "upi",
            **upi_fields(),
        },
    ).json()

    receipt = res["receipt"]
    assert len(receipt["lines"]) == 3
    assert receipt["total"] == 60000
    # All three lines share the one number — the receipt is the unit.
    assert {line["ledger_id"] for line in receipt["lines"]} == set(enrolled["ledgers"].values())

    detail = admin.get(f"/students/{enrolled['id']}").json()
    assert detail["balance"] == 0
    assert len(detail["receipts"]) == 1


def test_overpaying_a_line_is_rejected(admin: TestClient, enrolled):
    res = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5001}],
            "mode": "cash",
        },
    )

    assert res.status_code == 400
    assert "exceeds the outstanding balance" in res.json()["detail"]


def test_overpaying_against_a_stale_balance_is_rejected(admin: TestClient, enrolled):
    """The balance is re-read from the view inside the transaction, so a client
    holding a stale page cannot pay a line someone else already settled."""
    admission = enrolled["ledgers"]["admission"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": admission, "amount_paid": 4000}], "mode": "cash"}
    )

    res = admin.post(
        "/payments", json={"lines": [{"ledger_id": admission, "amount_paid": 5000}], "mode": "cash"}
    )

    assert res.status_code == 400  # only 1,000 is left


def test_upi_payments_require_txn_time_and_payee_name(admin: TestClient, enrolled):
    admission = enrolled["ledgers"]["admission"]
    base = {"lines": [{"ledger_id": admission, "amount_paid": 5000}], "mode": "upi"}

    missing_both = admin.post("/payments", json=base)
    assert missing_both.status_code == 400
    assert "transaction ID, transaction time and payee name" in missing_both.json()["detail"]

    missing_payee = admin.post(
        "/payments", json={**base, "upi_txn_time": upi_fields()["upi_txn_time"]}
    )
    assert missing_payee.status_code == 400

    missing_time = admin.post(
        "/payments", json={**base, "upi_payee_name": "Ramesh Kumar"}
    )
    assert missing_time.status_code == 400

    missing_id = admin.post(
        "/payments",
        json={**base, **{k: v for k, v in upi_fields().items() if k != "upi_txn_id"}},
    )
    assert missing_id.status_code == 400

    ok = admin.post("/payments", json={**base, **upi_fields()})
    assert ok.status_code == 201


def test_a_upi_transaction_id_cannot_be_used_twice(admin: TestClient, enrolled):
    """The reference is normalised (trimmed, upper-cased), unique across fee AND
    misc receipts, and released when the receipt is cancelled."""
    admission = enrolled["ledgers"]["admission"]
    tuition = enrolled["ledgers"]["tuition"]
    fields = {**upi_fields(), "upi_txn_id": "  utr123456  "}

    first = admin.post(
        "/payments",
        json={"lines": [{"ledger_id": admission, "amount_paid": 1000}], "mode": "upi", **fields},
    )
    assert first.status_code == 201
    assert first.json()["receipt"]["upi_txn_id"] == "UTR123456"

    # Same reference, different casing, on another fee receipt.
    dup_fee = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": tuition, "amount_paid": 1000}],
            "mode": "upi",
            **{**fields, "upi_txn_id": "utr123456"},
        },
    )
    assert dup_fee.status_code == 409
    assert first.json()["receipt_no"] in dup_fee.json()["detail"]

    # ... and on a misc receipt.
    dup_misc = admin.post(
        "/misc-receipts",
        json={
            "student_id": enrolled["id"], "misc_fee_type_code": "fine",
            "amount": 100, "mode": "upi", **fields,
        },
    )
    assert dup_misc.status_code == 409

    # A multi-line receipt shares one reference across its own lines — that is fine.
    multi = admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": tuition, "amount_paid": 1000},
                {"ledger_id": enrolled["ledgers"]["lab"], "amount_paid": 1000},
            ],
            "mode": "upi", **upi_fields(),
        },
    )
    assert multi.status_code == 201

    # Cancelling the receipt releases the reference for reuse.
    cancel = admin.post(
        f"/receipts/{first.json()['receipt_no']}/cancel", json={"reason": "wrong amount"}
    )
    assert cancel.status_code == 204
    reuse = admin.post(
        "/payments",
        json={"lines": [{"ledger_id": tuition, "amount_paid": 1000}], "mode": "upi", **fields},
    )
    assert reuse.status_code == 201

    # Cash payments never carry one.
    cash = admin.post(
        "/payments",
        json={"lines": [{"ledger_id": tuition, "amount_paid": 500}], "mode": "cash", **fields},
    )
    assert cash.status_code == 201
    assert cash.json()["receipt"]["upi_txn_id"] is None


def test_upi_misc_receipts_require_txn_time_and_payee_name(admin: TestClient, enrolled):
    base = {
        "student_id": enrolled["id"],
        "misc_fee_type_code": "fine",
        "amount": 100,
        "mode": "upi",
    }

    res = admin.post("/misc-receipts", json=base)
    assert res.status_code == 400
    assert "transaction time and payee name" in res.json()["detail"]

    ok = admin.post("/misc-receipts", json={**base, **upi_fields()})
    assert ok.status_code == 201


def test_zero_and_negative_payments_are_rejected(admin: TestClient, enrolled):
    for amount in (0, -100):
        res = admin.post(
            "/payments",
            json={
                "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": amount}],
                "mode": "cash",
            },
        )
        assert res.status_code == 422, amount


def test_a_failed_line_rolls_back_the_whole_receipt(admin: TestClient, enrolled):
    """A receipt is one transaction: if the second line overpays, the first must
    not be left committed on its own."""
    res = admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000},
                {"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 999999},
            ],
            "mode": "cash",
        },
    )
    assert res.status_code == 400

    detail = admin.get(f"/students/{enrolled['id']}").json()
    assert detail["total_paid"] == 0
    assert detail["receipts"] == []


def test_paid_on_is_stamped_by_the_server(admin: TestClient, enrolled):
    """Bills are always "now" — the client cannot backdate one."""
    res = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
            "paid_on": "1999-01-01T00:00:00Z",  # ignored — not part of the schema
        },
    ).json()

    assert not res["receipt"]["paid_on"].startswith("1999")


def test_cancelling_a_receipt_voids_every_line_together(admin: TestClient, enrolled):
    """The receipt is the unit the student was handed — a three-line receipt is
    cancelled as one, not line by line."""
    paid = admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000},
                {"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 50000},
            ],
            "mode": "cash",
        },
    ).json()

    res = admin.post(
        f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Entered twice"}
    )
    assert res.status_code == 204

    detail = admin.get(f"/students/{enrolled['id']}").json()
    receipt = detail["receipts"][0]
    assert receipt["status"] == "cancelled"
    # The balance comes back for free — the view only counts ACTIVE receipts.
    assert detail["total_paid"] == 0
    assert detail["balance"] == 60000


def test_a_cancelled_receipt_leaves_the_collections_day_book(admin: TestClient, enrolled):
    paid = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    ).json()
    assert admin.get("/reports/collections").json()["total"] == 5000

    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Mistake"})

    assert admin.get("/reports/collections").json()["total"] == 0


def test_a_receipt_is_never_hard_deleted(admin: TestClient, enrolled):
    paid = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    ).json()
    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Mistake"})

    receipts = admin.get("/receipts").json()["items"]

    assert len(receipts) == 1
    assert receipts[0]["status"] == "cancelled"
    assert receipts[0]["cancelled_reason"] == "Mistake"


def test_cancelling_a_receipt_twice_is_rejected(admin: TestClient, enrolled):
    paid = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    ).json()
    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Mistake"})

    res = admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Again"})

    assert res.status_code == 400


def test_cancellation_is_audited(admin: TestClient, enrolled):
    paid = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    ).json()
    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Duplicate"})

    entry = next(
        a
        for a in admin.get("/audit-log").json()["items"]
        if a["action"] == "fee_receipt_cancelled"
    )
    assert entry["amount"] == 5000
    assert entry["ref"] == paid["receipt_no"]
    assert "Duplicate" in entry["detail"]


def test_the_receipt_document_matches_the_pdf_contract(admin: TestClient, enrolled):
    """`components/pdf/receiptDocs.tsx` takes these exact props — so the PDF layer
    needs no changes."""
    admin.post(f"/batches/{enrolled['batch_id']}/generate-roll-numbers")
    paid = admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 50000},
                {"ledger_id": enrolled["ledgers"]["lab"], "amount_paid": 5000},
            ],
            "mode": "upi",
            **upi_fields(),
        },
    ).json()

    doc = admin.get(f"/receipts/{paid['receipt_no']}/document").json()

    assert doc.keys() >= {
        "receiptNo", "date", "studentName", "rollNo", "course", "batch", "mode",
        "upi_txn_time", "upi_payee_name", "lines", "total", "cancelled",
    }
    assert doc["upi_payee_name"] == "Ramesh Kumar"
    assert doc["rollNo"] == "BT-CSE-2024-001"
    assert doc["total"] == 55000
    assert doc["cancelled"] is False
    assert {line["fee_type"] for line in doc["lines"]} == {"tuition", "lab"}


# --- concessions ----------------------------------------------------------

def test_a_concession_lowers_the_balance_and_is_audited(admin: TestClient, enrolled):
    """A concession is a waiver granted at the moment of collection: it pulls
    `amount_due` down first, then the payment is validated against the
    newly-lowered balance — same mechanic as a dropout waiver."""
    tuition = enrolled["ledgers"]["tuition"]

    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": tuition, "amount_paid": 45000, "concession": 5000}],
            "mode": "cash",
        },
    )

    detail = admin.get(f"/students/{enrolled['id']}").json()
    line = next(l for l in detail["ledgers"] if l["id"] == tuition)
    assert line["amount_due"] == 45000  # 50,000 − 5,000 concession
    assert line["amount_paid"] == 45000
    assert line["balance"] == 0
    assert line["payment_status"] == "paid"

    audit = admin.get("/audit-log").json()["items"]
    granted = next(a for a in audit if a["action"] == "concession_granted")
    assert granted["amount"] == 5000
    assert granted["ref"] == tuition


def test_a_concession_cannot_exceed_the_outstanding_balance(admin: TestClient, enrolled):
    tuition = enrolled["ledgers"]["tuition"]

    res = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": tuition, "amount_paid": 100, "concession": 999999}],
            "mode": "cash",
        },
    )

    assert res.status_code == 400
    assert "exceeds the outstanding balance" in res.json()["detail"]


def test_a_negative_concession_is_rejected(admin: TestClient, enrolled):
    tuition = enrolled["ledgers"]["tuition"]

    res = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": tuition, "amount_paid": 100, "concession": -1}],
            "mode": "cash",
        },
    )

    assert res.status_code == 422  # ge=0 on the schema


# --- misc receipts -------------------------------------------------------

def test_a_misc_receipt_is_excluded_from_the_students_due_and_paid(admin: TestClient, enrolled):
    """A misc receipt has no ledger line. Folding it into total_paid would make a
    student's Paid exceed their Due."""
    admin.post(
        "/misc-receipts",
        json={
            "student_id": enrolled["id"],
            "misc_fee_type_code": "library_fine",
            "amount": 250,
            "mode": "cash",
        },
    )

    detail = admin.get(f"/students/{enrolled['id']}").json()

    assert detail["total_paid"] == 0  # untouched
    assert detail["balance"] == 60000  # untouched
    assert detail["misc_collected"] == 250  # its own total


def test_a_misc_receipt_still_counts_as_collection(admin: TestClient, enrolled):
    admin.post(
        "/misc-receipts",
        json={"student_id": enrolled["id"], "misc_fee_type_code": "id_reissue", "amount": 250, "mode": "cash"},
    )

    day_book = admin.get("/reports/collections").json()

    assert day_book["total"] == 250
    assert day_book["rows"][0]["kind"] == "misc"
    assert day_book["rows"][0]["particulars"] == "ID reissue"


def test_a_misc_receipt_concession_is_recorded_alongside_the_net_amount(
    admin: TestClient, enrolled
):
    """A misc receipt has no `amount_due` to pull down, so `amount` is the net
    figure actually collected and `concession` is kept purely for the printed
    receipt and the audit trail."""
    res = admin.post(
        "/misc-receipts",
        json={
            "student_id": enrolled["id"],
            "misc_fee_type_code": "id_reissue",
            "amount": 200,
            "concession": 50,
            "mode": "cash",
        },
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["amount"] == 200
    assert body["concession"] == 50

    audit = admin.get("/audit-log").json()["items"]
    granted = next(a for a in audit if a["action"] == "concession_granted")
    assert granted["amount"] == 50


def test_a_misc_receipt_concession_cannot_meet_or_exceed_the_charge(
    admin: TestClient, enrolled
):
    res = admin.post(
        "/misc-receipts",
        json={
            "student_id": enrolled["id"],
            "misc_fee_type_code": "id_reissue",
            "amount": 200,
            "concession": 200,
            "mode": "cash",
        },
    )

    assert res.status_code == 400


def test_misc_receipt_numbers_use_their_own_sequence(admin: TestClient, enrolled):
    """MR-, on a counter of its own — a misc receipt must not consume a number
    from the RC- fee-receipt sequence."""
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )
    res = admin.post(
        "/misc-receipts",
        json={"student_id": enrolled["id"], "misc_fee_type_code": "fine", "amount": 100, "mode": "cash"},
    ).json()

    year = datetime.now(UTC).year
    assert res["receipt_no"] == f"MR-{year}-0001"  # not -0002: separate sequence


def test_cancelling_a_misc_receipt_is_a_soft_cancel(admin: TestClient, enrolled):
    receipt = admin.post(
        "/misc-receipts",
        json={"student_id": enrolled["id"], "misc_fee_type_code": "fine", "amount": 100, "mode": "cash"},
    ).json()

    res = admin.post(f"/misc-receipts/{receipt['id']}/cancel", json={"reason": "Waived"})

    assert res.status_code == 200
    assert res.json()["status"] == "cancelled"
    assert admin.get("/reports/collections").json()["total"] == 0
    assert len(admin.get("/misc-receipts").json()["items"]) == 1  # still there
