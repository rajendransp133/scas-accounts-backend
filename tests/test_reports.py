import pytest
from fastapi.testclient import TestClient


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
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    paid = admin.get("/reports/fee-status?payment_status=paid").json()
    assert [r["fee_type"] for r in paid["rows"]] == ["admission"]

    unpaid = admin.get("/reports/fee-status?payment_status=unpaid").json()
    assert {r["fee_type"] for r in unpaid["rows"]} == {"tuition", "lab"}

    by_dept = admin.get(f"/reports/fee-status?dept_id={academics['dept']['id']}").json()
    assert len(by_dept["rows"]) == 3

    by_sem = admin.get("/reports/fee-status?semester=1").json()
    assert {r["fee_type"] for r in by_sem["rows"]} == {"tuition", "lab"}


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
        json={"student_id": enrolled["id"], "fee_label": "Fine", "amount": 100, "mode": "upi"},
    )

    assert admin.get("/reports/collections?kind=fee").json()["total"] == 5000
    assert admin.get("/reports/collections?kind=misc").json()["total"] == 100
    assert admin.get("/reports/collections?mode=upi").json()["total"] == 100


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


def test_the_dashboard_kpis_add_up(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["tuition"], "amount_paid": 50000}],
            "mode": "cash",
        },
    )

    dash = admin.get("/dashboard").json()

    assert dash["total_students"] == 1
    assert dash["total_collected"] == 50000
    assert dash["outstanding_dues"] == 10000
    assert dash["dropouts_with_dues"] == 0
    assert len(dash["recent_receipts"]) == 1


def test_a_cancelled_receipt_leaves_the_dashboards_recent_list(admin: TestClient, enrolled):
    """It must not sit under "Recent Receipts" looking like money we took, when
    the collected total right above it already excludes it."""
    paid = admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    ).json()
    assert len(admin.get("/dashboard").json()["recent_receipts"]) == 1

    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Duplicate"})

    dash = admin.get("/dashboard").json()
    assert dash["recent_receipts"] == []
    assert dash["total_collected"] == 0  # and the total agrees


def test_the_dashboard_counts_dropouts_with_dues(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    assert admin.get("/dashboard").json()["dropouts_with_dues"] == 1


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


def test_the_student_list_carries_each_students_balance(admin: TestClient, enrolled):
    admin.post(f"/batches/{enrolled['batch_id']}/generate-roll-numbers")
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    rows = admin.get("/students").json()

    assert len(rows) == 1
    assert rows[0]["balance"] == 55000
    assert rows[0]["student_ref"] == "BT-CSE-2024-001"
    assert rows[0]["department"] == "Computer Science"


def test_the_student_list_searches_name_roll_and_application_no(admin: TestClient, enrolled):
    admin.post(f"/batches/{enrolled['batch_id']}/generate-roll-numbers")
    student = admin.get(f"/students/{enrolled['id']}").json()["student"]

    assert len(admin.get("/students?search=Asha").json()) == 1
    assert len(admin.get("/students?search=BT-CSE-2024-001").json()) == 1
    assert len(admin.get(f"/students?search={student['application_no']}").json()) == 1
    assert len(admin.get("/students?search=nobody").json()) == 0


def test_student_ref_falls_back_to_the_application_no_before_confirmation(
    admin: TestClient, admit
):
    provisional = admit("Not Yet Joined")

    row = next(r for r in admin.get("/students").json() if r["id"] == provisional["id"])

    assert row["roll_no"] is None
    assert row["student_ref"] == provisional["application_no"]
