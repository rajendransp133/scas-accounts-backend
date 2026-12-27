import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.ids import uid
from app.models import AuditLog, FeeLedger, Student


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """Factory: a confirmed student owing the sem-1 ladder (60,000)."""

    def _enrolled(name: str = "Asha Rao") -> str:
        student = admit(name)
        admin.post(f"/students/{student['id']}/confirm")
        return student["id"]

    return _enrolled


def pay_off(admin: TestClient, student_id: str) -> None:
    for ledger in admin.get(f"/students/{student_id}").json()["ledgers"]:
        if ledger["balance"] > 0:
            admin.post(
                "/payments",
                json={
                    "lines": [{"ledger_id": ledger["id"], "amount_paid": ledger["balance"]}],
                    "mode": "cash",
                },
            )


def assign(admin: TestClient, **overrides):
    body = {
        "misc_fee_type_code": "id_card",
        "amount": 500,
        "filters": {},
        **overrides,
    }
    return admin.post("/misc-assignments", json=body)


def misc_line(admin: TestClient, student_id: str, assignment_id: str) -> dict:
    return next(
        l
        for l in admin.get(f"/students/{student_id}").json()["ledgers"]
        if l["misc_assignment_id"] == assignment_id
    )


def pay_misc(admin: TestClient, student_id: str, ledger_id: str, amount, **extra):
    """Misc dues are collected only through a misc receipt."""
    return admin.post(
        "/misc-receipts",
        json={"student_id": student_id, "ledger_id": ledger_id, "amount": amount, "mode": "cash", **extra},
    )


def test_assigning_raises_one_pending_misc_line_per_student(admin: TestClient, enrolled):
    a, b = enrolled("Asha"), enrolled("Bala")

    res = assign(admin)

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["student_count"] == 2
    assert body["total_amount"] == 1000

    line = misc_line(admin, a, body["id"])
    assert line["fee_type"] == "misc"
    assert line["label"] == "ID card"
    assert line["semester_number"] == 1  # charged into the current semester
    assert line["fee_structure_id"] is None
    assert line["payment_status"] == "unpaid"
    assert line["balance"] == 500

    pending = admin.get(f"/students/{b}/pending").json()
    assert pending["total_outstanding"] == 60500
    # A misc due is collected by misc receipt, so it is listed apart from the
    # fee lines a fee receipt can settle.
    assert any(l["label"] == "ID card" for l in pending["misc_lines"])
    assert not any(l["fee_type"] == "misc" for l in pending["lines"])


def test_filters_pick_the_set_and_unticked_students_are_skipped(
    admin: TestClient, enrolled, admit, academics
):
    a, b, c = enrolled("Asha"), enrolled("Bala"), enrolled("Chitra")
    admit("Provisional Pat")  # status filter defaults to active only
    cancelled = admit("Never Came")
    admin.post(f"/students/{cancelled['id']}/cancel-admission", json={"reason": "no-show"})
    pay_off(admin, c)

    preview = admin.post(
        "/misc-assignments/preview",
        json={"batch_id": [academics["batch"]["id"]], "payment_status": "unpaid"},
    ).json()
    assert {r["student_id"] for r in preview["items"]} == {a, b}

    everyone = admin.post(
        "/misc-assignments/preview", json={"status": []}
    ).json()
    names = {r["student_name"] for r in everyone["items"]}
    assert "Provisional Pat" in names
    assert "Never Came" not in names  # a cancelled admission is never targeted

    res = assign(
        admin, filters={"payment_status": "unpaid"}, exclude_student_ids=[b]
    )
    assert res.json()["student_count"] == 1
    assert misc_line(admin, a, res.json()["id"])["balance"] == 500
    with pytest.raises(StopIteration):
        misc_line(admin, b, res.json()["id"])


def test_nothing_matching_is_refused(admin: TestClient, enrolled):
    enrolled()
    res = assign(admin, filters={"current_semester": [7]})
    assert res.status_code == 400
    assert "No students match" in res.json()["detail"]


def test_a_misc_line_pays_partially_then_fully_and_a_cancelled_receipt_reopens_it(
    admin: TestClient, enrolled
):
    sid = enrolled()
    aid = assign(admin).json()["id"]
    ledger_id = misc_line(admin, sid, aid)["id"]

    first = pay_misc(admin, sid, ledger_id, 200)
    assert first.status_code == 201, first.text
    assert first.json()["receipt_no"].startswith("MR-")
    assert first.json()["fee_label"] == "ID card"
    assert first.json()["misc_fee_type_code"] == "id_card"
    assert first.json()["ledger_id"] == ledger_id
    assert misc_line(admin, sid, aid)["payment_status"] == "partial"

    pay_misc(admin, sid, ledger_id, 300)
    assert misc_line(admin, sid, aid)["payment_status"] == "paid"

    admin.post(f"/misc-receipts/{first.json()['id']}/cancel", json={"reason": "typo"})
    line = misc_line(admin, sid, aid)
    assert line["payment_status"] == "partial"
    assert line["balance"] == 200


def test_overpaying_a_misc_line_is_refused(admin: TestClient, enrolled):
    sid = enrolled()
    aid = assign(admin).json()["id"]
    ledger_id = misc_line(admin, sid, aid)["id"]
    res = pay_misc(admin, sid, ledger_id, 501)
    assert res.status_code == 400


def test_a_student_can_carry_two_misc_charges_but_never_one_assignment_twice(
    admin: TestClient, enrolled, db: Session
):
    sid = enrolled()
    first = assign(admin).json()["id"]
    assign(admin, misc_fee_type_code="id_card", amount=300)

    misc = [l for l in admin.get(f"/students/{sid}").json()["ledgers"] if l["fee_type"] == "misc"]
    assert len(misc) == 2

    db.add(
        FeeLedger(
            id=uid(),
            student_id=sid,
            misc_assignment_id=first,
            fee_type="misc",
            semester_number=1,
            amount_due=500,
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_an_unpaid_misc_charge_alone_blocks_promotion(admin: TestClient, enrolled):
    """The misc due counts in the balance, so the dues gate sees it."""
    sid = enrolled()
    pay_off(admin, sid)
    assign(admin)

    res = admin.post("/students/advance", json={"student_ids": [sid]})

    assert res.json() == {"promoted": 0, "graduated": 0, "dropped_out": 1, "promoted_with_dues": 0}


def test_cancelling_an_assignment_waives_only_the_unpaid_remainder(
    admin: TestClient, enrolled, db: Session
):
    paid_in_part, untouched = enrolled("Asha"), enrolled("Bala")
    aid = assign(admin).json()["id"]
    pay_misc(admin, paid_in_part, misc_line(admin, paid_in_part, aid)["id"], 200)

    res = admin.post(f"/misc-assignments/{aid}/cancel", json={"reason": "Raised by mistake"})
    assert res.status_code == 204, res.text

    kept = misc_line(admin, paid_in_part, aid)
    assert kept["amount_due"] == 200 and kept["amount_paid"] == 200
    assert kept["payment_status"] == "paid"  # the 200 collected stays collected
    assert misc_line(admin, untouched, aid)["amount_due"] == 0

    row = admin.get("/misc-assignments").json()["items"][0]
    assert row["status"] == "cancelled"
    assert row["total_collected"] == 200
    assert row["outstanding"] == 0

    actions = db.execute(select(AuditLog.action, AuditLog.amount)).all()
    assert ("misc_fee_assigned", 500) in actions
    assert ("misc_assignment_cancelled", 800) in actions
    assert sum(1 for a, _ in actions if a == "fee_waived") == 2

    again = admin.post(f"/misc-assignments/{aid}/cancel", json={"reason": "again"})
    assert again.status_code == 409


def test_cancelling_clears_a_dropout_whose_last_due_was_the_misc_charge(
    admin: TestClient, enrolled, db: Session
):
    sid = enrolled()
    pay_off(admin, sid)
    aid = assign(admin).json()["id"]
    admin.post("/students/advance", json={"student_ids": [sid]})  # diverted
    pay_off_except_misc = [
        l
        for l in admin.get(f"/students/{sid}").json()["ledgers"]
        if l["balance"] > 0 and l["fee_type"] != "misc"
    ]
    for l in pay_off_except_misc:
        admin.post(
            "/payments",
            json={"lines": [{"ledger_id": l["id"], "amount_paid": l["balance"]}], "mode": "cash"},
        )
    assert db.get(Student, sid).status == "dropout_pending_dues"

    admin.post(f"/misc-assignments/{aid}/cancel", json={"reason": "waived"})

    db.expire_all()
    assert db.get(Student, sid).status == "dropout_cleared"


def test_assignment_drilldown_lists_each_students_status(admin: TestClient, enrolled):
    a, b = enrolled("Asha"), enrolled("Bala")
    aid = assign(admin).json()["id"]
    pay_misc(admin, a, misc_line(admin, a, aid)["id"], 500)

    rows = admin.get(f"/misc-assignments/{aid}/students").json()["items"]
    assert {(r["student_id"], r["payment_status"]) for r in rows} == {(a, "paid"), (b, "unpaid")}

    unpaid = admin.get(f"/misc-assignments/{aid}/students?payment_status=unpaid").json()
    assert unpaid["total"] == 1


def test_the_misc_fee_type_can_never_be_priced_by_a_structure(admin: TestClient, academics):
    res = admin.post(
        "/fee-structures",
        json={
            "course_id": academics["course"]["id"],
            "applicable_batch_id": None,
            "semester_number": None,
            "fee_type": "misc",
            "amount": 100,
        },
    )
    assert res.status_code == 400


def test_bulk_assignment_is_owner_only(accounts: TestClient):
    assert accounts.get("/misc-assignments").status_code == 403
    assert accounts.post("/misc-assignments/preview", json={}).status_code == 403
    assert accounts.post(
        "/misc-assignments", json={"misc_fee_type_code": "fine", "amount": 1, "filters": {}}
    ).status_code == 403
    assert accounts.get("/misc-assignments/x/students").status_code == 403
    assert accounts.post("/misc-assignments/x/cancel", json={"reason": "r"}).status_code == 403


def test_fee_status_narrows_to_one_misc_type_across_assignments(admin: TestClient, enrolled):
    """'Who hasn't paid the ID card fee' — every id_card assignment, nothing else."""
    a, b, c = enrolled("Asha"), enrolled("Bala"), enrolled("Chitra")
    first = assign(admin, exclude_student_ids=[c]).json()["id"]
    assign(admin, filters={"search": "Chitra"})  # a second id_card assignment
    assign(admin, misc_fee_type_code="fine", amount=100)  # a different type
    pay_misc(admin, a, misc_line(admin, a, first)["id"], 500)

    report = admin.get(
        "/reports/fee-status", params={"misc_fee_type": "id_card", "payment_status": "unpaid"}
    ).json()

    assert {r["student_id"] for r in report["rows"]} == {b, c}
    assert report["summary"]["totalOutstanding"] == 1000  # id_card only, not the fine or tuition


def test_paid_assigned_misc_shows_under_misc_collected_without_double_counting(
    admin: TestClient, enrolled
):
    """A paid bulk-assigned misc due is a ledger payment (inside total_paid)
    even though a misc receipt collected it; the report also shows it under
    Misc Collected, by type — and the all-in total must not count it twice."""
    sid = enrolled()
    aid = assign(admin).json()["id"]
    pay_misc(admin, sid, misc_line(admin, sid, aid)["id"], 200)
    admin.post(
        "/misc-receipts",
        json={"student_id": sid, "misc_fee_type_code": "fine", "amount": 50, "mode": "cash"},
    )

    report = admin.get("/reports/fee-status").json()
    (row,) = [r for r in report["rows"] if r["student_id"] == sid]

    assert {c["code"] for c in report["misc_type_columns"]} == {"id_card", "fine"}
    assert row["misc_types"] == {"id_card": 200, "fine": 50}
    assert row["misc_collected"] == 250
    assert row["total_paid"] == 200
    assert row["total_collected"] == 250  # 200 ledger + 50 receipt, not 450
    assert report["summary"]["totalMiscCollected"] == 250
    assert report["summary"]["totalCollected"] == 200
    assert report["summary"]["totalOverallCollected"] == 250


# --- misc dues are collected only through a misc receipt ---------------------


def test_a_fee_receipt_refuses_a_misc_due(admin: TestClient, enrolled):
    sid = enrolled()
    aid = assign(admin).json()["id"]
    ledger_id = misc_line(admin, sid, aid)["id"]

    res = admin.post(
        "/payments", json={"lines": [{"ledger_id": ledger_id, "amount_paid": 100}], "mode": "cash"}
    )

    assert res.status_code == 400
    assert "misc receipt" in res.json()["detail"]
    assert misc_line(admin, sid, aid)["balance"] == 500


def test_a_misc_receipt_refuses_a_regular_fee_line_and_another_students_due(
    admin: TestClient, enrolled
):
    a, b = enrolled("Asha"), enrolled("Bala")
    aid = assign(admin).json()["id"]
    tuition = next(l for l in admin.get(f"/students/{a}").json()["ledgers"] if l["fee_type"] != "misc")

    assert pay_misc(admin, a, tuition["id"], 100).status_code == 400
    assert pay_misc(admin, a, misc_line(admin, b, aid)["id"], 100).status_code == 404


def test_settling_a_misc_due_counts_in_paid_not_in_misc_collected(admin: TestClient, enrolled):
    """The settling receipt is a ledger payment; only ad-hoc misc receipts form
    the separate misc_collected total (invariant 10)."""
    sid = enrolled()
    aid = assign(admin).json()["id"]
    before = admin.get(f"/students/{sid}").json()

    pay_misc(admin, sid, misc_line(admin, sid, aid)["id"], 500)
    admin.post(
        "/misc-receipts",
        json={"student_id": sid, "misc_fee_type_code": "fine", "amount": 50, "mode": "cash"},
    )

    after = admin.get(f"/students/{sid}").json()
    assert after["total_paid"] == before["total_paid"] + 500
    assert after["balance"] == before["balance"] - 500
    assert after["misc_collected"] == 50
    assert len(after["misc_receipts"]) == 2


def test_a_concession_on_a_misc_due_lowers_it_and_is_audited(
    admin: TestClient, enrolled, db: Session
):
    sid = enrolled()
    aid = assign(admin).json()["id"]
    ledger_id = misc_line(admin, sid, aid)["id"]

    too_much = pay_misc(admin, sid, ledger_id, 450, concession=100)  # 450 > 500 - 100
    assert too_much.status_code == 400

    res = pay_misc(admin, sid, ledger_id, 400, concession=100)

    assert res.status_code == 201, res.text
    assert res.json()["concession"] == 100
    line = misc_line(admin, sid, aid)
    assert line["amount_due"] == 400 and line["payment_status"] == "paid"
    assert ("concession_granted", 100) in db.execute(select(AuditLog.action, AuditLog.amount)).all()


def test_settling_the_last_misc_due_clears_a_dropout_and_cancelling_reopens_it(
    admin: TestClient, enrolled, db: Session
):
    sid = enrolled()
    pay_off(admin, sid)
    aid = assign(admin).json()["id"]
    admin.post("/students/advance", json={"student_ids": [sid]})  # diverted over the misc due
    for l in admin.get(f"/students/{sid}").json()["ledgers"]:
        if l["balance"] > 0 and l["fee_type"] != "misc":
            admin.post(
                "/payments",
                json={"lines": [{"ledger_id": l["id"], "amount_paid": l["balance"]}], "mode": "cash"},
            )
    db.expire_all()
    assert db.get(Student, sid).status == "dropout_pending_dues"

    receipt = pay_misc(admin, sid, misc_line(admin, sid, aid)["id"], 500).json()
    db.expire_all()
    assert db.get(Student, sid).status == "dropout_cleared"

    admin.post(f"/misc-receipts/{receipt['id']}/cancel", json={"reason": "bounced"})
    db.expire_all()
    assert db.get(Student, sid).status == "dropout_pending_dues"
    assert misc_line(admin, sid, aid)["balance"] == 500
