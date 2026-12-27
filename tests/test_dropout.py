import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def enrolled(admin: TestClient, admit):
    """Confirmed student: admission 5,000 + tuition 50,000 + lab 5,000 = 60,000."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    detail = admin.get(f"/students/{student['id']}").json()
    return {
        "id": student["id"],
        "ledgers": {l["fee_type"]: l["id"] for l in detail["ledgers"]},
    }


def ledgers_of(admin: TestClient, student_id: str) -> dict:
    detail = admin.get(f"/students/{student_id}").json()
    return {l["fee_type"]: l for l in detail["ledgers"]}


def test_the_dropout_processing_fee_survives_a_waive_everything(admin: TestClient, enrolled):
    """THE ordering invariant: waivers are applied BEFORE the exit fee is raised,
    so the fee can never be caught up in the write-off. It is charged on the way
    out and is not waivable — even when the operator waives every line they were
    shown."""
    waivers = [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()]

    res = admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={"reason": "Left the college", "waivers": waivers},
    )
    assert res.status_code == 200

    ledgers = ledgers_of(admin, enrolled["id"])
    assert ledgers["dropout_processing"]["amount_due"] == 2000
    assert ledgers["dropout_processing"]["balance"] == 2000

    # Everything they *were* shown is written off; only the exit fee remains.
    assert ledgers["tuition"]["balance"] == 0
    assert ledgers["lab"]["balance"] == 0
    assert admin.get(f"/students/{enrolled['id']}").json()["balance"] == 2000


def test_waiving_everything_leaves_the_student_pending_dues_not_cleared(
    admin: TestClient, enrolled
):
    """The corollary: because the exit fee is raised after the waivers, a student
    who waived everything still owes it — so they reconcile to pending_dues."""
    waivers = [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()]

    res = admin.post(
        f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": waivers}
    )

    assert res.json()["status"] == "dropout_pending_dues"


def test_a_kept_line_stays_payable(admin: TestClient, enrolled):
    """waive: false means the college still intends to collect it."""
    res = admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [
                {"ledger_id": enrolled["ledgers"]["tuition"], "waive": False},
                {"ledger_id": enrolled["ledgers"]["lab"], "waive": True},
                {"ledger_id": enrolled["ledgers"]["admission"], "waive": True},
            ],
        },
    ).json()

    ledgers = ledgers_of(admin, enrolled["id"])
    assert ledgers["tuition"]["balance"] == 50000  # kept payable
    assert ledgers["lab"]["balance"] == 0  # waived
    assert res["status"] == "dropout_pending_dues"


def test_a_waiver_lowers_amount_due_rather_than_adding_a_credit(admin: TestClient, enrolled):
    """A write-off is recorded by pulling amount_due down to what was actually
    collected — there is no credit row, and no negative receipt."""
    tuition = enrolled["ledgers"]["tuition"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": tuition, "amount_paid": 20000}], "mode": "cash"}
    )

    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={"reason": "Left", "waivers": [{"ledger_id": tuition, "waive": True}]},
    )

    row = ledgers_of(admin, enrolled["id"])["tuition"]
    assert row["amount_due"] == 20000  # pulled down from 50,000 to what was paid
    assert row["amount_paid"] == 20000
    assert row["balance"] == 0
    assert row["payment_status"] == "paid"


def test_every_waiver_is_audited_with_its_amount(admin: TestClient, enrolled):
    """A write-off is money the college chose not to collect — the owner has to be
    able to see who chose that."""
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [
                {"ledger_id": enrolled["ledgers"]["tuition"], "waive": True},
                {"ledger_id": enrolled["ledgers"]["lab"], "waive": True},
            ],
        },
    )

    waived = [a for a in admin.get("/audit-log").json()["items"] if a["action"] == "fee_waived"]

    assert len(waived) == 2
    assert sorted(a["amount"] for a in waived) == [5000, 50000]
    assert all(a["actor_name"] == "Owner" for a in waived)


def test_the_actor_comes_from_the_token_not_the_request(admin: TestClient, enrolled):
    """The old client-side workflow took `actorId` as an argument, meaning the
    caller told the audit log who they were. It now comes from the JWT."""
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    entry = next(a for a in admin.get("/audit-log").json()["items"] if a["action"] == "dropout_initiated")

    assert entry["actor_name"] == "Owner"


def test_clearing_the_balance_moves_a_dropout_to_cleared(admin: TestClient, enrolled):
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()],
        },
    )
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_pending_dues"

    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    )

    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_cleared"


def test_cancelling_the_receipt_puts_a_cleared_dropout_back_into_pending_dues(
    admin: TestClient, enrolled
):
    """Reconcile runs on cancellation too — voiding the payment must restore both
    the balance and the status."""
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()],
        },
    )
    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    paid = admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    ).json()
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_cleared"

    admin.post(f"/receipts/{paid['receipt_no']}/cancel", json={"reason": "Bounced"})

    assert (
        admin.get(f"/students/{enrolled['id']}").json()["student"]["status"]
        == "dropout_pending_dues"
    )


def test_reconcile_never_touches_a_graduate_who_still_owes_money(admin: TestClient, enrolled):
    """The guard that matters most. A graduate can leave owing money; payments and
    cancellations both run reconcile. Without the exemption, settling a graduate's
    leftover dues would silently reclassify them as a dropout."""
    admin.post("/students/graduate", json={"student_ids": [enrolled["id"]]})
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "graduated"

    # Pay off everything they still owed.
    for fee_type, ledger_id in enrolled["ledgers"].items():
        row = ledgers_of(admin, enrolled["id"])[fee_type]
        admin.post(
            "/payments",
            json={
                "lines": [{"ledger_id": ledger_id, "amount_paid": row["balance"]}],
                "mode": "cash",
            },
        )

    after = admin.get(f"/students/{enrolled['id']}").json()
    assert after["balance"] == 0
    assert after["student"]["status"] == "graduated"  # NOT dropout_cleared


def test_reconcile_never_touches_an_active_student(admin: TestClient, enrolled):
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": enrolled["ledgers"]["admission"], "amount_paid": 5000}],
            "mode": "cash",
        },
    )

    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "active"


def test_a_dropout_cannot_be_initiated_twice(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    res = admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Again", "waivers": []})

    assert res.status_code == 400


def test_a_graduate_cannot_drop_out(admin: TestClient, enrolled):
    admin.post("/students/graduate", json={"student_ids": [enrolled["id"]]})

    res = admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    assert res.status_code == 400


def test_a_waiver_cannot_reach_another_students_ledger(admin: TestClient, admit, enrolled):
    """The waiver list is client-supplied — it must be checked against ownership."""
    victim = admit("Someone Else")
    admin.post(f"/students/{victim['id']}/confirm")
    victim_ledgers = ledgers_of(admin, victim["id"])
    victim_tuition = victim_ledgers["tuition"]["id"]

    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={"reason": "Left", "waivers": [{"ledger_id": victim_tuition, "waive": True}]},
    )

    # The victim's tuition is untouched.
    assert ledgers_of(admin, victim["id"])["tuition"]["balance"] == 50000


def test_the_dropout_records_a_status_history_entry(admin: TestClient, enrolled):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Family reasons", "waivers": []})

    history = admin.get(f"/students/{enrolled['id']}").json()["status_history"]
    entry = next(h for h in history if h["to_status"] == "dropout_initiated")

    assert entry["from_status"] == "active"
    assert entry["reason"] == "Family reasons"


def _clear_the_dropout(admin: TestClient, enrolled: dict) -> None:
    """Drop the student out and pay off everything so they land on
    dropout_cleared — the only status readmission is allowed from."""
    admin.post(
        f"/students/{enrolled['id']}/dropout",
        json={
            "reason": "Left",
            "waivers": [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()],
        },
    )
    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    )
    assert admin.get(f"/students/{enrolled['id']}").json()["student"]["status"] == "dropout_cleared"


def test_readmitting_a_cleared_dropout_reactivates_them_in_a_new_batch_and_semester(admin: TestClient, enrolled, academics, reasons):
    _clear_the_dropout(admin, enrolled)
    new_batch = admin.post(
        "/batches", json={"course_id": academics["course"]["id"], "start_year": 2026}
    ).json()

    res = admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={"new_batch_id": new_batch["id"], "semester_number": 3, "reason_id": reasons["readmit"]},
    )

    assert res.status_code == 200, res.text
    student = res.json()
    assert student["status"] == "active"
    assert student["batch_id"] == new_batch["id"]
    assert student["current_semester"] == 3
    assert student["roll_no"] is None  # reset — a fresh one is minted for the new batch


def test_readmitting_a_dropout_still_owing_money_is_rejected(admin: TestClient, enrolled, academics, reasons):
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})
    assert (
        admin.get(f"/students/{enrolled['id']}").json()["student"]["status"]
        == "dropout_pending_dues"
    )

    res = admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={"new_batch_id": academics["batch"]["id"], "semester_number": 1, "reason_id": reasons["readmit"]},
    )

    assert res.status_code == 400


def test_readmission_must_stay_within_the_original_course(admin: TestClient, enrolled, academics, reasons):
    _clear_the_dropout(admin, enrolled)

    other_course = admin.post(
        "/courses",
        json={
            "dept_id": academics["dept"]["id"],
            "code": "BT-ECE",
            "name": "B.Tech ECE",
            "level": "UG",
            "duration_years": 4,
        },
    ).json()
    other_batch = admin.post(
        "/batches", json={"course_id": other_course["id"], "start_year": 2026}
    ).json()

    res = admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={"new_batch_id": other_batch["id"], "semester_number": 1, "reason_id": reasons["readmit"]},
    )

    assert res.status_code == 400


def test_readmission_rejects_a_semester_beyond_the_course(admin: TestClient, enrolled, academics, reasons):
    _clear_the_dropout(admin, enrolled)

    res = admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={"new_batch_id": academics["batch"]["id"], "semester_number": 9, "reason_id": reasons["readmit"]},
    )

    assert res.status_code == 400


def test_readmission_accrues_the_target_semesters_fees(admin: TestClient, enrolled, academics, reasons):
    _clear_the_dropout(admin, enrolled)

    admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={
            "new_batch_id": academics["batch"]["id"],
            "semester_number": 2,
            "reason_id": reasons["readmit"],
        },
    )

    ledgers = ledgers_of(admin, enrolled["id"])
    assert "tuition" in ledgers  # sem-2 tuition line accrued
    sem2_tuition = [
        l
        for l in admin.get(f"/students/{enrolled['id']}").json()["ledgers"]
        if l["fee_type"] == "tuition" and l["semester_number"] == 2
    ]
    assert len(sem2_tuition) == 1
    assert sem2_tuition[0]["amount_due"] == 45000


def test_readmission_is_audited(admin: TestClient, enrolled, academics, reasons):
    _clear_the_dropout(admin, enrolled)

    admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={
            "new_batch_id": academics["batch"]["id"],
            "semester_number": 2,
            "reason_id": reasons["readmit"],
        },
    )

    entry = next(a for a in admin.get("/audit-log").json()["items"] if a["action"] == "readmitted")
    assert entry["student_id"] == enrolled["id"]


def test_the_admission_fee_is_charged_into_semester_one(admin: TestClient, enrolled):
    """No semester-less 'one-time' lines: admission sits in Sem 1."""
    assert ledgers_of(admin, enrolled["id"])["admission"]["semester_number"] == 1


def test_the_dropout_processing_fee_lands_on_the_current_semester(
    admin: TestClient, enrolled
):
    """The exit fee follows the semester the student leaves from — promote a
    paid-up student to Sem 2 first, so a default of 1 would show."""
    lines = [
        {"ledger_id": l["id"], "amount_paid": l["balance"]}
        for l in ledgers_of(admin, enrolled["id"]).values()
    ]
    assert admin.post("/payments", json={"lines": lines, "mode": "cash"}).status_code == 201
    res = admin.post("/students/advance", json={"student_ids": [enrolled["id"]]})
    assert res.json()["promoted"] == 1

    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": []})

    assert ledgers_of(admin, enrolled["id"])["dropout_processing"]["semester_number"] == 2


def test_returning_into_a_semester_the_dropout_waived_charges_it_again(
    admin: TestClient, enrolled, academics, reasons
):
    """The dropout waived Sem-1 tuition down to what had been paid (nothing), so a
    plain "skip fee types that already have a line" would readmit the student into
    Sem 1 for free. They must owe the new batch's price."""
    waivers = [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()]
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": waivers})
    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    )
    new_batch = admin.post(
        "/batches", json={"course_id": academics["course"]["id"], "start_year": 2027}
    ).json()

    res = admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={
            "new_batch_id": new_batch["id"], "semester_number": 1,
            "reason_id": reasons["readmit"], "note": "Back after three years",
        },
    )

    assert res.status_code == 200, res.text
    ledgers = ledgers_of(admin, enrolled["id"])
    assert ledgers["tuition"]["balance"] == 45000  # the course-wide price, not the old batch's 50,000
    assert ledgers["lab"]["balance"] == 5000
    entry = next(a for a in admin.get("/audit-log").json()["items"] if a["action"] == "readmitted"
                 and a["student_id"] == enrolled["id"] and "Rejoining" in a["detail"])
    assert "Back after three years" in entry["detail"]


def test_readmission_counts_what_was_already_paid_in_that_semester(
    admin: TestClient, enrolled, academics, reasons
):
    """Half the tuition was paid before leaving; on return the line is raised to
    the new price, and the payment counts toward it."""
    tuition = enrolled["ledgers"]["tuition"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": tuition, "amount_paid": 20000}], "mode": "cash"}
    )
    waivers = [{"ledger_id": lid, "waive": True} for lid in enrolled["ledgers"].values()]
    admin.post(f"/students/{enrolled['id']}/dropout", json={"reason": "Left", "waivers": waivers})
    exit_fee = ledgers_of(admin, enrolled["id"])["dropout_processing"]["id"]
    admin.post(
        "/payments", json={"lines": [{"ledger_id": exit_fee, "amount_paid": 2000}], "mode": "cash"}
    )

    admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={
            "new_batch_id": academics["batch"]["id"], "semester_number": 1,
            "reason_id": reasons["readmit"],
        },
    )

    line = ledgers_of(admin, enrolled["id"])["tuition"]
    assert line["amount_due"] == 50000  # this batch's override price
    assert line["amount_paid"] == 20000
    assert line["balance"] == 30000


def test_a_readmission_reason_must_be_a_readmit_reason(
    admin: TestClient, enrolled, academics, reasons
):
    _clear_the_dropout(admin, enrolled)

    res = admin.post(
        f"/students/{enrolled['id']}/readmit",
        json={
            "new_batch_id": academics["batch"]["id"], "semester_number": 1,
            "reason_id": reasons["transfer"],
        },
    )

    assert res.status_code == 400
