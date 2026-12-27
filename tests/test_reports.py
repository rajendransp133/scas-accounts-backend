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
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    return {
        "id": student["id"],
        "batch_id": student["batch_id"],
        "ledgers": {l["fee_type"]: l["id"] for l in detail["ledgers"]},
    }


def test_fee_status_includes_a_graduate_who_still_owes_money(admin: TestClient, enrolled):
    """The report must NOT default to active-only — a graduate or dropout with an
    outstanding balance is exactly who the outstanding report is for."""
    admin.post("/students/graduate", json={"student_ids": [enrolled["id"]]})

    report = admin.get("/reports/fee-status").json()

    rows = [r for r in report["rows"] if r["student_id"] == enrolled["id"]]
    assert rows, "a graduate with dues vanished from the report"
    assert all(r["student_status"] == "graduated" for r in rows)
    assert report["summary"]["totalOutstanding"] == 60000


def test_fee_status_includes_a_dropout_who_still_owes_money(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    report = admin.get("/reports/fee-status").json()

    statuses = {r["student_status"] for r in report["rows"]}
    assert statuses == {"dropout_pending_dues"}
    # 60,000 of fees + the 2,000 exit fee, none of it waived
    assert report["summary"]["totalOutstanding"] == 62000


def test_fee_status_filters_narrow_the_rows(admin: TestClient, enrolled, academics):
    """Rows are pivoted per (student, semester) — admission is charged into
    semester 1, so it shares the one sem-1 row with tuition+lab, with fee types
    as a column dimension (`fee_types`). Status filters narrow the lines."""
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    paid = admin.get("/reports/fee-status?payment_status=paid").json()
    assert len(paid["rows"]) == 1
    assert set(paid["rows"][0]["fee_types"]) == {"admission"}

    unpaid = admin.get("/reports/fee-status?payment_status=unpaid").json()
    assert len(unpaid["rows"]) == 1
    assert set(unpaid["rows"][0]["fee_types"]) == {"tuition", "lab"}

    by_dept = admin.get(f"/reports/fee-status?dept_id={academics['dept']['id']}").json()
    assert len(by_dept["rows"]) == 1  # admission sits in the semester-1 row

    by_sem = admin.get("/reports/fee-status?semester=1").json()
    assert len(by_sem["rows"]) == 1
    assert by_sem["rows"][0]["semester_number"] == 1
    assert set(by_sem["rows"][0]["fee_types"]) == {"admission", "tuition", "lab"}


def test_fee_status_carries_misc_collected_apart_from_the_ledger_totals(
    admin: TestClient, enrolled
):
    """A misc receipt has no ledger line, so it must show up as its own figure
    on every one of the student's rows without inflating total_paid/balance —
    otherwise Paid could exceed Due (invariant #10)."""
    admin.post(
        "/misc-receipts",
        json={"student_id": enrolled["id"], "misc_fee_type_code": "fine", "amount": 250, "mode": "cash"},
    )

    report = admin.get("/reports/fee-status").json()
    rows = [r for r in report["rows"] if r["student_id"] == enrolled["id"]]

    assert rows, "the enrolled student vanished from the report"
    assert all(r["misc_collected"] == 250 for r in rows)
    assert all(r["total_paid"] == 0 for r in rows)  # unaffected by the misc receipt
    assert all(r["total_collected"] == 250 for r in rows)
    assert report["summary"]["totalMiscCollected"] == 250
    assert report["summary"]["totalCollected"] == 0
    assert report["summary"]["totalOverallCollected"] == 250


def test_fee_status_splits_misc_collected_by_type(admin: TestClient, enrolled):
    """The Misc Collected column expands into one column per misc type — the
    split must add back up to misc_collected, and the column list covers the
    whole filtered set."""
    for code, amount in (("fine", 100), ("fine", 150), ("id_card", 75)):
        admin.post(
            "/misc-receipts",
            json={"student_id": enrolled["id"], "misc_fee_type_code": code, "amount": amount, "mode": "cash"},
        )

    report = admin.get("/reports/fee-status").json()
    rows = [r for r in report["rows"] if r["student_id"] == enrolled["id"]]

    assert {c["code"]: c["label"] for c in report["misc_type_columns"]} == {
        "fine": "Fine",
        "id_card": "ID card",
    }
    assert all(r["misc_types"] == {"fine": 250, "id_card": 75} for r in rows)
    assert all(r["misc_collected"] == 325 for r in rows)


def test_fee_status_rows_carry_the_contact_phones(admin: TestClient, enrolled):
    """The report doubles as a call sheet — every pivot row carries the
    student's phone and the guardian's phone."""
    rows = admin.get("/reports/fee-status").json()["rows"]

    assert rows
    assert all(r["phone"] == "9840012345" for r in rows)
    assert all(r["guardian_phone"] == "9840098765" for r in rows)


def test_outstanding_excl_dropouts_excludes_only_the_dropout_leg(
    admin: TestClient, admit
):
    """The extra card: same outstanding figure, minus students in dropout
    statuses. The everything-included total must not change (invariant #7)."""
    payer = admit("Payer")
    leaver = admit("Leaver")
    admin.post(f"/students/{payer['id']}/confirm")
    admin.post(f"/students/{leaver['id']}/confirm")
    admin.post(f"/students/{leaver['id']}/dropout", json={"reason": "Left", "waivers": []})

    summary = admin.get("/reports/fee-status").json()["summary"]
    # Each owes 60,000; the dropout also picks up the 2,000 exit fee.
    assert summary["totalOutstanding"] == 122000
    assert summary["totalOutstandingExclDropouts"] == 60000

    progress = admin.get("/progress").json()
    assert progress["outstanding_dues"] == 122000
    assert progress["outstanding_excl_dropouts"] == 60000


def test_collection_rows_carry_upi_details_only_for_upi(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 10000}],
            "mode": "upi",
            **upi_fields(),
        },
    )

    rows = admin.get("/reports/collections").json()["rows"]
    upi_row = next(r for r in rows if r["mode"] == "upi")
    cash_row = next(r for r in rows if r["mode"] == "cash")

    assert upi_row["upi_payee_name"] == "Ramesh Kumar"
    assert upi_row["upi_txn_time"] is not None
    assert cash_row["upi_payee_name"] is None
    assert cash_row["upi_txn_time"] is None


def test_the_summary_rolls_up_by_department(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 20000}],
            "mode": "cash",
        },
    )

    summary = admin.get("/reports/fee-status").json()["summary"]

    assert summary["totalDue"] == 60000
    assert summary["totalCollected"] == 20000
    assert summary["totalOutstanding"] == 40000
    assert summary["byPaymentStatus"] == {"unpaid": 2, "partial": 1, "paid": 0}
    assert summary["byDepartment"][0]["department"] == "Computer Science"
    assert summary["byDepartment"][0]["outstanding"] == 40000


def test_the_day_book_splits_cash_and_upi(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 50000}],
            "mode": "upi",
            **upi_fields(),
        },
    )

    day_book = admin.get("/reports/collections").json()

    assert day_book["total"] == 55000
    assert day_book["cash_total"] == 5000
    assert day_book["upi_total"] == 50000


def test_the_day_book_filters_by_kind_and_mode(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )
    admin.post(
        "/misc-receipts",
        json={
            "student_id": enrolled["id"],
            "misc_fee_type_code": "fine",
            "amount": 100,
            "mode": "upi",
            **upi_fields(),
        },
    )

    assert admin.get("/reports/collections?kind=fee").json()["total"] == 5000
    assert admin.get("/reports/collections?kind=misc").json()["total"] == 100
    assert admin.get("/reports/collections?mode=upi").json()["total"] == 100


def test_the_day_book_filters_by_fee_type_and_misc_type(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [
                {"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000},
                {"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 1000},
            ],
            "mode": "cash",
        },
    )
    for code, amount in (("fine", 100), ("id_card", 40)):
        admin.post(
            "/misc-receipts",
            json={"student_id": enrolled["id"], "misc_fee_type_code": code, "amount": amount, "mode": "cash"},
        )

    def total(qs: str) -> int:
        return admin.get(f"/reports/collections?{qs}").json()["total"]

    assert total("kind=fee&fee_type=tuition") == 1000
    assert total("kind=fee&fee_type=tuition&fee_type=admission") == 6000
    assert total("kind=misc&misc_fee_type=fine") == 100
    # Both kinds, each narrowed independently.
    assert total("fee_type=admission&misc_fee_type=id_card") == 5040
    # A narrowed kind next to an unrestricted one.
    assert total("fee_type=tuition") == 1000 + 140


def test_pending_fees_lists_only_what_is_still_owed(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    pending = admin.get(f"/students/{enrolled['id']}/pending").json()

    assert pending["total_outstanding"] == 55000
    assert {l["fee_type"] for l in pending["lines"]} == {"tuition", "lab"}  # admission is settled


def test_the_fee_preview_separates_due_now_from_on_confirmation(
    admin: TestClient, academics
):
    """The admissions form's live preview: only the admission fee is payable now;
    the sem-1 ladder accrues on confirmation."""
    preview = admin.get(f"/reports/fee-preview?batch_id={academics['batch']['id']}").json()

    assert [f["fee_type"] for f in preview["due_now"]] == ["admission"]
    assert preview["due_now_total"] == 5000

    assert {f["fee_type"] for f in preview["on_confirmation"]} == {"tuition", "lab"}
    assert preview["on_confirmation_total"] == 55000  # 50,000 override + 5,000 lab


def test_a_cancelled_receipt_leaves_the_collected_totals(admin: TestClient, enrolled):
    """A cancelled receipt is money the college did NOT take — the totals must
    drop the moment it is voided (the old /dashboard test, ported to /progress)."""
    paid = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    ).json()
    assert admin.get("/progress").json()["total_collected"] == 5000

    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Duplicate"})

    assert admin.get("/progress").json()["total_collected"] == 0


def test_progress_counts_students_by_status_after_a_dropout(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    by_status = {
        s["name"]: s["value"]
        for s in admin.get("/progress").json()["by_student_status"]
    }
    assert by_status == {"dropout_pending_dues": 1}


def test_progress_reports_the_collection_rate(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 30000}],
            "mode": "cash",
        },
    )

    progress = admin.get("/progress").json()

    assert progress["total_students"] == 1
    assert progress["active_students"] == 1
    assert progress["total_collected"] == 30000
    assert progress["collection_rate"] == 50.0  # 30,000 of 60,000
    assert progress["fee_status_split"] == [
        {"name": "unpaid", "value": 2},
        {"name": "partial", "value": 1},
        {"name": "paid", "value": 0},
    ]
    assert progress["by_student_status"] == [{"name": "active", "value": 1}]


def test_progress_charts_twelve_months_of_collections(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    months = admin.get("/progress").json()["monthly_collections"]

    assert len(months) == 12
    assert months[-1]["amount"] == 5000  # this month
    assert all(m["amount"] == 0 for m in months[:-1])  # empty months still appear


def test_progress_splits_collections_by_payment_mode(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 20000}],
            "mode": "upi",
            **upi_fields(),
        },
    )

    split = {row["mode"]: row["amount"] for row in admin.get("/progress").json()["payment_mode_split"]}

    assert split == {"cash": 5000, "upi": 20000}


def test_the_student_list_carries_each_students_balance(admin: TestClient, enrolled):
    admin.post(f"/batches/{enrolled['batch_id']}/generate-roll-numbers")
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    rows = admin.get("/students").json()["items"]

    assert len(rows) == 1
    assert rows[0]["balance"] == 55000
    assert rows[0]["student_ref"] == "BT-CSE-2024-001"
    assert rows[0]["department"] == "Computer Science"


def test_the_student_list_searches_name_roll_and_application_no(admin: TestClient, enrolled):
    admin.post(f"/batches/{enrolled['batch_id']}/generate-roll-numbers")
    student = admin.get(f"/students/{enrolled['id']}").json()["student"]

    assert admin.get("/students?search=Asha").json()["total"] == 1
    assert admin.get("/students?search=BT-CSE-2024-001").json()["total"] == 1
    assert admin.get(f"/students?search={student['application_no']}").json()["total"] == 1
    assert admin.get("/students?search=nobody").json()["total"] == 0


def test_student_ref_falls_back_to_the_application_no_before_confirmation(
    admin: TestClient, admit
):
    provisional = admit("Not Yet Joined")

    row = next(
        r for r in admin.get("/students").json()["items"] if r["id"] == provisional["id"]
    )

    assert row["roll_no"] is None
    assert row["student_ref"] == provisional["application_no"]
