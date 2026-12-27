"""The report filters added for search/filter parity: fee-status search +
fee-type, and the collections day-book's search / academic / semester scopes."""

from datetime import UTC, datetime
from itertools import count

from fastapi.testclient import TestClient

# Merge into a payment payload whenever mode="upi" — both fields are mandatory
# for that mode (services/payments.py).
_UTR = count(1)


def upi_fields() -> dict:
    """A fresh UPI payload each call — the transaction ID is unique per receipt."""
    return {
        "upi_txn_time": datetime.now(UTC).isoformat(),
        "upi_payee_name": "Ramesh Kumar",
        "upi_txn_id": f"UTR{next(_UTR):09d}",
    }


def _enroll_and_pay(admin: TestClient, admit, name: str) -> dict:
    """Admit, confirm (accrues the sem-1 ladder) and pay the admission fee,
    so both the fee-status report and the collections day-book have rows."""
    student = admit(name)
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    admission_ledger = next(
        l for l in detail["ledgers"] if l["fee_type"] == "admission"
    )
    res = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": admission_ledger["id"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )
    assert res.status_code == 201, res.text
    return admin.get(f"/students/{student['id']}").json()


# --- fee-status -----------------------------------------------------------

def test_fee_status_search_matches_name_and_ref(admin: TestClient, admit):
    admit("Asha Rao")
    target = admit("Balan Kumar")

    by_name = admin.get("/reports/fee-status?search=balan").json()
    assert by_name["rows"]
    assert {r["student_name"] for r in by_name["rows"]} == {"Balan Kumar"}

    by_ref = admin.get(
        f"/reports/fee-status?search={target['application_no']}"
    ).json()
    assert {r["student_name"] for r in by_ref["rows"]} == {"Balan Kumar"}

    # The summary is computed over the filtered rows, not the whole college.
    assert by_name["summary"]["totalDue"] == sum(
        r["total_due"] for r in by_name["rows"]
    )


def test_fee_status_accepts_repeated_semester_params(admin: TestClient, admit):
    """The multi-select filter's wire format is a repeated query param
    (?semester=1&semester=2) — a single value must keep working too."""
    student = admit("Asha Rao")
    admin.post(f"/students/{student['id']}/confirm")

    single = admin.get("/reports/fee-status?semester=1").json()
    assert single["rows"]
    assert all(r["semester_number"] == 1 for r in single["rows"])

    repeated = admin.get("/reports/fee-status?semester=1&semester=2").json()
    assert repeated["rows"] == single["rows"]


# --- collections ----------------------------------------------------------

def test_collections_search(admin: TestClient, admit):
    _enroll_and_pay(admin, admit, "Asha Rao")
    _enroll_and_pay(admin, admit, "Balan Kumar")

    report = admin.get("/reports/collections?search=balan").json()
    assert report["rows"]
    assert {r["student_name"] for r in report["rows"]} == {"Balan Kumar"}

    receipt_no = report["rows"][0]["receipt_no"]
    by_receipt = admin.get(f"/reports/collections?search={receipt_no}").json()
    assert [r["receipt_no"] for r in by_receipt["rows"]] == [receipt_no]


def test_collections_academic_scope(admin: TestClient, academics: dict, admit):
    _enroll_and_pay(admin, admit, "Asha Rao")

    dept_id = academics["dept"]["id"]
    course_id = academics["course"]["id"]

    assert admin.get(f"/reports/collections?dept_id={dept_id}").json()["rows"]
    assert admin.get(f"/reports/collections?course_id={course_id}").json()["rows"]

    # A department with no receipts filters everything out.
    empty_dept = admin.post(
        "/departments", json={"code": "MTH", "name": "Mathematics"}
    ).json()
    assert (
        admin.get(f"/reports/collections?dept_id={empty_dept['id']}").json()["rows"]
        == []
    )

    # Repeated params (the multi-select's wire format) union rather than the
    # second value silently overriding the first.
    both = admin.get(
        f"/reports/collections?dept_id={dept_id}&dept_id={empty_dept['id']}"
    ).json()
    assert both["rows"], "the student's real department must still match"


def test_collections_semester_filter_includes_admission_but_not_misc(
    admin: TestClient, admit
):
    detail = _enroll_and_pay(admin, admit, "Asha Rao")
    # Also pay a sem-1 line so semester=1 has something to show.
    tuition = next(l for l in detail["ledgers"] if l["fee_type"] == "tuition")
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": tuition["id"], "amount_paid": 1000}],
            "mode": "upi",
            **upi_fields(),
        },
    )
    misc = admin.post(
        "/misc-receipts",
        json={
            "student_id": detail["student"]["id"],
            "misc_fee_type_code": "id_card",
            "amount": 100,
            "concession": 0,
            "mode": "cash",
        },
    )
    assert misc.status_code == 201, misc.text

    sem1 = admin.get("/reports/collections?semester=1").json()
    assert sem1["rows"]
    # Admission is charged into semester 1, so its receipt counts there; the
    # misc receipt has no ledger line and no semester, so it drops out.
    assert all(r["semester_number"] == 1 for r in sem1["rows"])
    assert {r["kind"] for r in sem1["rows"]} == {"fee"}
    assert len(sem1["rows"]) == 2  # the admission line and the tuition line
