"""Bulk fee-structure upsert and college-wide assignment.

The grid editor saves a whole course in one request, and the college-wide
action sets a fee as every course's default — optionally charging students
already sitting in the targeted semester, immediately and idempotently.
"""

from fastapi.testclient import TestClient


def _structures(admin: TestClient, course_id: str) -> list[dict]:
    return admin.get("/fee-structures", params={"course_id": course_id}).json()["items"]


def _line(admin: TestClient, course_id: str, fee_type: str, semester) -> dict | None:
    for row in _structures(admin, course_id):
        if (
            row["fee_type"] == fee_type
            and row["semester_number"] == semester
            and row["applicable_batch_id"] is None
        ):
            return row
    return None


# --- bulk upsert ----------------------------------------------------------

def test_bulk_creates_then_updates_instead_of_409(admin: TestClient, academics: dict):
    course_id = academics["course"]["id"]
    items = [
        {"course_id": course_id, "semester_number": 1, "fee_type": "exam", "amount": 1500},
        {"course_id": course_id, "semester_number": 2, "fee_type": "exam", "amount": 1500},
    ]

    res = admin.post("/fee-structures/bulk", json={"items": items})
    assert res.status_code == 200, res.text
    assert res.json() == {"created": 2, "updated": 0}

    items[0]["amount"] = 1800
    res = admin.post("/fee-structures/bulk", json={"items": items})
    assert res.json() == {"created": 0, "updated": 2}
    assert _line(admin, course_id, "exam", 1)["amount"] == 1800


def test_bulk_upserts_one_time_rows_despite_null_semester(admin: TestClient, academics: dict):
    """NULLS NOT DISTINCT: the admission row (batch NULL, semester NULL) must be
    updated in place, never duplicated."""
    course_id = academics["course"]["id"]  # fixture already set admission = 5000

    res = admin.post(
        "/fee-structures/bulk",
        json={"items": [{"course_id": course_id, "fee_type": "admission", "amount": 6000}]},
    )
    assert res.json() == {"created": 0, "updated": 1}

    rows = [r for r in _structures(admin, course_id) if r["fee_type"] == "admission"]
    assert len(rows) == 1
    assert rows[0]["amount"] == 6000


def test_bulk_rejects_the_same_line_twice_in_one_payload(admin: TestClient, academics: dict):
    course_id = academics["course"]["id"]
    item = {"course_id": course_id, "semester_number": 1, "fee_type": "exam", "amount": 1500}
    res = admin.post("/fee-structures/bulk", json={"items": [item, item]})
    assert res.status_code == 400
    assert "twice" in res.json()["detail"]


def test_bulk_validates_every_row(admin: TestClient, academics: dict):
    course_id = academics["course"]["id"]

    one_time_with_semester = {
        "course_id": course_id, "semester_number": 1, "fee_type": "admission", "amount": 100,
    }
    assert admin.post("/fee-structures/bulk", json={"items": [one_time_with_semester]}).status_code == 400

    unknown_type = {
        "course_id": course_id, "semester_number": 1, "fee_type": "no_such_fee", "amount": 100,
    }
    assert admin.post("/fee-structures/bulk", json={"items": [unknown_type]}).status_code == 404


def test_a_batch_override_must_name_a_batch_of_the_same_course(admin: TestClient, academics: dict):
    other_course = admin.post(
        "/courses",
        json={
            "dept_id": academics["dept"]["id"],
            "code": "BCOM",
            "name": "B.Com",
            "level": "UG",
            "duration_years": 3,
        },
    ).json()

    res = admin.post(
        "/fee-structures",
        json={
            "course_id": other_course["id"],
            "applicable_batch_id": academics["batch"]["id"],  # a BT-CSE batch
            "semester_number": 1,
            "fee_type": "tuition",
            "amount": 30000,
        },
    )
    assert res.status_code == 400
    assert "does not belong" in res.json()["detail"]


def test_bulk_is_owner_only(accounts: TestClient):
    res = accounts.post("/fee-structures/bulk", json={"items": []})
    assert res.status_code in (403, 422)  # 403 before validation either way
    res = accounts.post(
        "/fee-structures/bulk",
        json={"items": [{"course_id": "x", "semester_number": 1, "fee_type": "exam", "amount": 1}]},
    )
    assert res.status_code == 403


# --- college-wide assignment ---------------------------------------------

def test_college_wide_semester_scope_skips_courses_that_end_earlier(
    admin: TestClient, academics: dict
):
    short = admin.post(
        "/courses",
        json={
            "dept_id": academics["dept"]["id"],
            "code": "CERT",
            "name": "Certificate Course",
            "level": "NCVERT",
            "duration_years": 1,  # final semester = 2
        },
    ).json()

    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "exam", "amount": 1500, "scope": "semester", "semester_number": 3},
    )
    assert res.status_code == 200, res.text
    assert res.json()["structures_upserted"] == 1  # only the 4-year course has a sem 3

    assert _line(admin, academics["course"]["id"], "exam", 3) is not None
    assert _line(admin, short["id"], "exam", 3) is None


def test_college_wide_all_semesters_covers_each_course_ladder(admin: TestClient, academics: dict):
    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "library", "amount": 500, "scope": "all_semesters"},
    )
    assert res.json()["structures_upserted"] == 8  # duration 4 years → sems 1..8
    for sem in range(1, 9):
        assert _line(admin, academics["course"]["id"], "library", sem)["amount"] == 500


def test_college_wide_charges_active_students_now_and_only_once(
    admin: TestClient, admit
):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")  # active, sem 1

    before = admin.get(f"/students/{student['id']}").json()["balance"]

    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "exam", "amount": 1500, "scope": "current_semesters"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["students_charged"] == 1

    detail = admin.get(f"/students/{student['id']}").json()
    exam_lines = [
        l for l in detail["ledgers"] if l["fee_type"] == "exam" and l["semester_number"] == 1
    ]
    assert len(exam_lines) == 1
    assert exam_lines[0]["amount_due"] == 1500
    assert detail["balance"] == before + 1500

    # Applying again must not double-charge anyone.
    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "exam", "amount": 1500, "scope": "current_semesters"},
    )
    assert res.json()["students_charged"] == 0
    detail = admin.get(f"/students/{student['id']}").json()
    assert detail["balance"] == before + 1500

    # And the decision is on the audit trail.
    log = admin.get("/audit-log", params={"action": "college_fee_applied"}).json()["items"]
    assert len(log) == 2


def test_college_wide_never_touches_provisional_students(admin: TestClient, admit):
    student = admit()  # provisional — never confirmed

    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "exam", "amount": 1500, "scope": "semester", "semester_number": 1},
    )
    assert res.status_code == 200, res.text
    assert res.json()["students_charged"] == 0

    ledgers = admin.get(f"/students/{student['id']}").json()["ledgers"]
    assert all(l["fee_type"] != "exam" for l in ledgers)


def test_college_wide_can_defer_charging(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")

    res = admin.post(
        "/fee-structures/apply-college",
        json={
            "fee_type": "exam",
            "amount": 1500,
            "scope": "current_semesters",
            "charge_current_students": False,
        },
    )
    assert res.json()["students_charged"] == 0
    ledgers = admin.get(f"/students/{student['id']}").json()["ledgers"]
    assert all(l["fee_type"] != "exam" for l in ledgers)


def test_college_wide_rejects_one_time_fee_types(admin: TestClient, academics: dict):
    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "admission", "amount": 5000, "scope": "all_semesters"},
    )
    assert res.status_code == 400
    assert "one-time" in res.json()["detail"]


def test_college_wide_semester_scope_needs_a_semester(admin: TestClient, academics: dict):
    res = admin.post(
        "/fee-structures/apply-college",
        json={"fee_type": "exam", "amount": 1500, "scope": "semester"},
    )
    assert res.status_code == 400
