"""Fee types as a master table, batch auto-derivation, and the course-level set."""

from fastapi.testclient import TestClient


# --- fee types --------------------------------------------------------------

def test_fee_types_are_seeded_with_the_nine_defaults(admin: TestClient):
    codes = {t["code"] for t in admin.get("/fee-types").json()["items"]}
    assert codes == {
        "admission",
        "tuition",
        "lab",
        "exam",
        "library",
        "hostel",
        "transport",
        "dropout_processing",
        "misc",  # bulk misc assignments land on this one
    }


def test_admission_and_dropout_processing_are_protected_and_one_time(admin: TestClient):
    by_code = {t["code"]: t for t in admin.get("/fee-types").json()["items"]}
    assert by_code["admission"]["is_one_time"] is True
    assert by_code["admission"]["protected"] is True
    assert by_code["dropout_processing"]["is_one_time"] is True
    assert by_code["dropout_processing"]["protected"] is True
    assert by_code["tuition"]["protected"] is False


def test_accounts_can_list_but_not_create_fee_types(accounts: TestClient):
    assert accounts.get("/fee-types").status_code == 200
    res = accounts.post("/fee-types", json={"code": "sports", "label": "Sports", "is_one_time": False})
    assert res.status_code == 403


def test_admin_can_add_a_new_fee_type(admin: TestClient):
    res = admin.post(
        "/fee-types", json={"code": "sports", "label": "Sports Fee", "is_one_time": False}
    )
    assert res.status_code == 201
    body = res.json()
    assert body == {
        "code": "sports",
        "label": "Sports Fee",
        "is_one_time": False,
        "protected": False,
        "priceable": True,
    }


def test_a_duplicate_fee_type_code_is_rejected(admin: TestClient):
    admin.post("/fee-types", json={"code": "sports", "label": "Sports", "is_one_time": False})
    res = admin.post("/fee-types", json={"code": "sports", "label": "Again", "is_one_time": False})
    assert res.status_code == 409


def test_editing_a_fee_types_one_time_flag_is_blocked_when_protected(admin: TestClient):
    """`admission` and `dropout_processing` are hard-coded as one-time in the
    lifecycle workflows — flipping the flag here would desync the two."""
    res = admin.put("/fee-types/admission", json={"label": "Admission", "is_one_time": False})
    assert res.status_code == 400
    assert "cannot change" in res.json()["detail"]


def test_editing_a_fee_types_label_is_allowed_even_when_protected(admin: TestClient):
    res = admin.put("/fee-types/admission", json={"label": "Admission Fee", "is_one_time": True})
    assert res.status_code == 200
    assert res.json()["label"] == "Admission Fee"


def test_an_unprotected_fee_types_one_time_flag_can_change(admin: TestClient):
    admin.post("/fee-types", json={"code": "sports", "label": "Sports", "is_one_time": False})
    res = admin.put("/fee-types/sports", json={"label": "Sports", "is_one_time": True})
    assert res.status_code == 200
    assert res.json()["is_one_time"] is True


# --- fee structures validated against the fee-types table ------------------

def test_a_fee_structure_rejects_an_unknown_fee_type(admin: TestClient, academics: dict):
    res = admin.post(
        "/fee-structures",
        json={
            "course_id": academics["course"]["id"],
            "applicable_batch_id": None,
            "semester_number": 1,
            "fee_type": "nonexistent",
            "amount": 1000,
        },
    )
    assert res.status_code == 404


def test_a_fee_structure_for_a_new_master_fee_type_honours_its_one_time_flag(
    admin: TestClient, academics: dict
):
    admin.post("/fee-types", json={"code": "sports", "label": "Sports", "is_one_time": True})

    # One-time: a semester is rejected.
    with_sem = admin.post(
        "/fee-structures",
        json={
            "course_id": academics["course"]["id"],
            "applicable_batch_id": None,
            "semester_number": 1,
            "fee_type": "sports",
            "amount": 1000,
        },
    )
    assert with_sem.status_code == 400

    without_sem = admin.post(
        "/fee-structures",
        json={
            "course_id": academics["course"]["id"],
            "applicable_batch_id": None,
            "semester_number": None,
            "fee_type": "sports",
            "amount": 1000,
        },
    )
    assert without_sem.status_code == 201


# --- batch auto end-year + name --------------------------------------------

def test_a_batch_end_year_and_name_are_derived_from_the_course_duration(
    admin: TestClient, academics: dict
):
    """`academics` builds a 4-year course starting 2024 — end year and name
    must follow, never be accepted from the client."""
    batch = academics["batch"]
    assert batch["start_year"] == 2024
    assert batch["end_year"] == 2028
    assert batch["batch_name"] == "2024-2028"


def test_updating_a_batchs_start_year_re_derives_the_end_year_and_name(
    admin: TestClient, academics: dict
):
    batch_id = academics["batch"]["id"]
    res = admin.put(
        f"/batches/{batch_id}",
        json={"course_id": academics["course"]["id"], "start_year": 2025},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["start_year"] == 2025
    assert body["end_year"] == 2029
    assert body["batch_name"] == "2025-2029"


# --- course levels -----------------------------------------------------

def test_a_course_accepts_every_level_in_the_new_set(admin: TestClient):
    dept = admin.post("/departments", json={"code": "ED", "name": "Education"}).json()
    for level in ("UG", "PG", "B.Ed", "NCVERT"):
        res = admin.post(
            "/courses",
            json={
                "dept_id": dept["id"],
                "code": f"C-{level}",
                "name": f"Course {level}",
                "level": level,
                "duration_years": 2,
            },
        )
        assert res.status_code == 201, res.text
        assert res.json()["level"] == level


def test_a_course_rejects_a_level_outside_the_new_set(admin: TestClient):
    dept = admin.post("/departments", json={"code": "ED2", "name": "Education 2"}).json()
    res = admin.post(
        "/courses",
        json={
            "dept_id": dept["id"],
            "code": "C-DIP",
            "name": "Diploma course",
            "level": "Diploma",
            "duration_years": 2,
        },
    )
    assert res.status_code == 422


def test_the_fee_type_list_marks_misc_as_not_priceable(admin: TestClient):
    """The fee grid offers only priceable types — a misc cell would fail the
    whole bulk save, since misc dues are assigned, never priced."""
    types = {t["code"]: t for t in admin.get("/fee-types").json()["items"]}
    assert types["misc"]["priceable"] is False
    assert types["admission"]["priceable"] is True
    assert types["tuition"]["priceable"] is True


def test_one_time_fees_save_through_the_bulk_grid(admin: TestClient, academics):
    course_id = academics["course"]["id"]
    res = admin.post(
        "/fee-structures/bulk",
        json={
            "items": [
                {"course_id": course_id, "applicable_batch_id": None, "semester_number": None,
                 "fee_type": "admission", "amount": 2500},
                {"course_id": course_id, "applicable_batch_id": None, "semester_number": None,
                 "fee_type": "dropout_processing", "amount": 1000},
            ]
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["created"] + res.json()["updated"] == 2
