import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """Confirmed student in BT-CSE, Sem 1: admission 5,000 + tuition 50,000 + lab
    5,000. Nothing paid yet."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    admin.post(f"/batches/{student['batch_id']}/generate-roll-numbers")
    return {"id": student["id"]}


@pytest.fixture
def ece(admin: TestClient, academics):
    """A second course whose Sem-1 prices differ: tuition 40,000, lab 5,000 —
    and no hostel, and nothing at all for Sem 2."""
    course = admin.post(
        "/courses",
        json={
            "dept_id": academics["dept"]["id"], "code": "BT-ECE", "name": "B.Tech ECE",
            "level": "UG", "duration_years": 4,
        },
    ).json()
    batch = admin.post("/batches", json={"course_id": course["id"], "start_year": 2024}).json()
    for fee_type, amount in (("tuition", 40000), ("lab", 5000)):
        res = admin.post(
            "/fee-structures",
            json={
                "course_id": course["id"], "applicable_batch_id": None,
                "semester_number": 1, "fee_type": fee_type, "amount": amount,
            },
        )
        assert res.status_code == 201, res.text
    return {"course": course, "batch": batch}


def _detail(admin: TestClient, student_id: str) -> dict:
    return admin.get(f"/students/{student_id}").json()


def _pay(admin: TestClient, student_id: str, fee_type: str, amount: int) -> None:
    line = next(l for l in _detail(admin, student_id)["ledgers"] if l["fee_type"] == fee_type)
    res = admin.post(
        "/payments",
        json={"lines": [{"ledger_id": line["id"], "amount_paid": amount}], "mode": "cash"},
    )
    assert res.status_code == 201, res.text


def _transfer(admin: TestClient, student_id: str, ece, reasons, semester: int = 1, **extra):
    return admin.post(
        f"/students/{student_id}/transfer",
        json={
            "target_batch_id": ece["batch"]["id"], "semester_number": semester,
            "reason_id": reasons["transfer"], **extra,
        },
    )


def _line(admin: TestClient, student_id: str, fee_type: str, semester: int = 1) -> dict:
    """The student's ledger line of a type in a semester."""
    lines = [
        l for l in _detail(admin, student_id)["ledgers"]
        if l["fee_type"] == fee_type and l["semester_number"] == semester
    ]
    return lines[-1]


def test_a_transfer_credits_what_was_paid_and_charges_the_rest(
    admin: TestClient, enrolled, ece, reasons
):
    _pay(admin, enrolled["id"], "tuition", 20000)  # of 50,000 — less than ECE's 40,000

    res = _transfer(admin, enrolled["id"], ece, reasons)

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["credit_applied"] == 20000
    assert body["surplus"] == 0
    student = body["student"]
    assert student["batch_id"] == ece["batch"]["id"]
    assert student["status"] == "active"
    assert student["roll_no"] is None  # belonged to the batch they left

    tuition = _line(admin, enrolled["id"], "tuition")
    assert tuition["amount_due"] == 40000  # the same line, repriced to ECE's tuition
    assert tuition["amount_paid"] == 20000  # ...with the earlier payment still on it
    assert tuition["balance"] == 20000
    assert _line(admin, enrolled["id"], "lab")["balance"] == 5000
    # Old unpaid remainders are written off; what's left is the admission fee
    # (a one-time line, untouched) plus the new course's balances.
    assert _detail(admin, enrolled["id"])["balance"] == 5000 + 20000 + 5000


def test_paying_more_than_the_new_course_charges_leaves_a_refundable_surplus(
    admin: TestClient, enrolled, ece, reasons
):
    _pay(admin, enrolled["id"], "tuition", 50000)  # ECE charges only 40,000

    body = _transfer(admin, enrolled["id"], ece, reasons).json()

    assert body["credit_applied"] == 40000
    assert body["surplus"] == 10000
    tuition = next(r for r in body["rows"] if r["fee_type"] == "tuition")
    assert (tuition["credit"], tuition["balance"], tuition["surplus"]) == (40000, 0, 10000)
    assert _line(admin, enrolled["id"], "tuition")["balance"] == 0
    for line in _detail(admin, enrolled["id"])["ledgers"]:
        assert line["amount_paid"] <= line["amount_due"]  # Paid never exceeds Due

    entry = next(
        a for a in admin.get("/audit-log").json()["items"] if a["action"] == "course_transferred"
    )
    assert entry["amount"] == 10000
    assert "refunded" in entry["detail"]


def test_money_paid_on_a_fee_the_new_course_does_not_charge_is_all_surplus(
    admin: TestClient, academics, admit, ece, reasons
):
    admin.post(
        "/fee-structures",
        json={
            "course_id": academics["course"]["id"], "applicable_batch_id": None,
            "semester_number": 1, "fee_type": "hostel", "amount": 8000,
        },
    )
    student = admit("Hostel Resident")
    admin.post(f"/students/{student['id']}/confirm")
    _pay(admin, student["id"], "hostel", 8000)

    body = _transfer(admin, student["id"], ece, reasons).json()

    hostel = next(r for r in body["rows"] if r["fee_type"] == "hostel")
    assert (hostel["old_paid"], hostel["new_fee"], hostel["credit"], hostel["surplus"]) == (
        8000, 0, 0, 8000,
    )
    assert body["surplus"] == 8000


def test_a_preview_changes_nothing(admin: TestClient, enrolled, ece):
    before = _detail(admin, enrolled["id"])

    preview = admin.get(
        f"/students/{enrolled['id']}/transfer-preview",
        params={"target_batch_id": ece["batch"]["id"], "semester_number": 1},
    )

    assert preview.status_code == 200
    assert preview.json()["to_course_name"] == "B.Tech ECE"
    after = _detail(admin, enrolled["id"])
    assert after["student"]["batch_id"] == before["student"]["batch_id"]
    assert len(after["ledgers"]) == len(before["ledgers"])


def test_earlier_semester_dues_survive_a_transfer(admin: TestClient, enrolled, ece, reasons):
    """Sem-1 is left unpaid and the owner promotes over it; a transfer from Sem 2
    replaces only Sem 2's old-course lines — the Sem-1 debt is still owed."""
    admin.post(
        "/students/advance",
        json={
            "student_ids": [enrolled["id"]],
            "dues_overrides": [
                {"student_id": enrolled["id"], "reason_id": reasons["promotion_override"]}
            ],
        },
    )
    assert _detail(admin, enrolled["id"])["balance"] == 60000 + 45000

    res = _transfer(admin, enrolled["id"], ece, reasons, semester=2)

    assert res.status_code == 200, res.text
    assert _detail(admin, enrolled["id"])["balance"] == 60000  # Sem 2's old lines waived, Sem 1 kept


def test_a_transfer_is_audited_and_recorded_with_the_reason_label(
    admin: TestClient, enrolled, ece, reasons
):
    _transfer(admin, enrolled["id"], ece, reasons, note="Prefers electronics")

    entry = next(
        a for a in admin.get("/audit-log").json()["items"] if a["action"] == "course_transferred"
    )
    assert entry["student_id"] == enrolled["id"]
    assert "Student request" in entry["detail"]
    assert "Prefers electronics" in entry["detail"]


def test_a_transfer_must_change_course_and_stay_inside_it(
    admin: TestClient, enrolled, academics, ece, reasons
):
    same_course = admin.post(
        f"/students/{enrolled['id']}/transfer",
        json={
            "target_batch_id": academics["batch"]["id"], "semester_number": 1,
            "reason_id": reasons["transfer"],
        },
    )
    assert same_course.status_code == 400

    beyond = _transfer(admin, enrolled["id"], ece, reasons, semester=9)
    assert beyond.status_code == 400

    wrong_reason = admin.post(
        f"/students/{enrolled['id']}/transfer",
        json={
            "target_batch_id": ece["batch"]["id"], "semester_number": 1,
            "reason_id": reasons["readmit"],
        },
    )
    assert wrong_reason.status_code == 400
    assert _detail(admin, enrolled["id"])["student"]["batch_id"] == academics["batch"]["id"]


def test_only_an_active_student_can_be_transferred(admin: TestClient, enrolled, ece, reasons):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    assert _transfer(admin, enrolled["id"], ece, reasons).status_code == 400
