from fastapi.testclient import TestClient


def test_provisional_admission_mints_an_application_no_but_no_roll_no(admit):
    student = admit()

    assert student["application_no"].startswith("APP-")
    assert student["roll_no"] is None
    assert student["status"] == "provisional"
    assert student["confirmed_on"] is None


def test_a_provisional_student_owes_only_the_admission_fee(admin: TestClient, admit):
    """No semester ladder yet — a no-show must never accrue tuition they will
    never owe."""
    student = admit()

    detail = admin.get(f"/students/{student['id']}").json()

    assert [l["fee_type"] for l in detail["ledgers"]] == ["admission"]
    assert detail["total_due"] == 5000
    assert detail["balance"] == 5000


def test_confirmation_mints_the_semester_1_ladder_but_no_roll_no(admin: TestClient, admit):
    student = admit()

    confirmed = admin.post(f"/students/{student['id']}/confirm").json()

    assert confirmed["status"] == "active"
    assert confirmed["roll_no"] is None
    assert confirmed["confirmed_on"] is not None

    detail = admin.get(f"/students/{student['id']}").json()
    ledger = {l["fee_type"]: l["amount_due"] for l in detail["ledgers"]}
    assert ledger == {"admission": 5000, "tuition": 50000, "lab": 5000}


def test_generating_roll_numbers_mints_one_for_a_confirmed_student(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")

    res = admin.post(f"/batches/{student['batch_id']}/generate-roll-numbers")
    assert res.status_code == 200
    assert res.json()["count"] == 1

    confirmed = admin.get(f"/students/{student['id']}").json()["student"]
    assert confirmed["roll_no"] == "BT-CSE-2024-001"


def test_the_batch_override_beats_the_course_default(admin: TestClient, admit):
    """The course default for sem-1 tuition is 45,000; this batch overrides it to
    50,000. The override must win."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")

    detail = admin.get(f"/students/{student['id']}").json()
    tuition = next(l for l in detail["ledgers"] if l["fee_type"] == "tuition")

    assert tuition["amount_due"] == 50000


def test_the_first_generation_run_rolls_a_batch_alphabetically(admin: TestClient, admit):
    """Confirmed out of admission order — Zara admitted first, Amit second —
    but the first roll-number run for a fresh batch still goes out
    alphabetically by name."""
    zara = admit("Zara Khan")
    amit = admit("Amit Verma")
    admin.post(f"/students/{zara['id']}/confirm")
    admin.post(f"/students/{amit['id']}/confirm")

    res = admin.post(f"/batches/{zara['batch_id']}/generate-roll-numbers")
    assert res.json()["count"] == 2

    zara_after = admin.get(f"/students/{zara['id']}").json()["student"]
    amit_after = admin.get(f"/students/{amit['id']}").json()["student"]

    assert amit_after["roll_no"] == "BT-CSE-2024-001"  # Amit sorts before Zara
    assert zara_after["roll_no"] == "BT-CSE-2024-002"


def test_a_later_generation_run_follows_admission_order_not_the_alphabet(
    admin: TestClient, admit
):
    """Once a batch has been rolled at least once, a later joiner takes the
    next number in admission order — they are not re-sorted by name into the
    middle of an already-rolled class."""
    zara = admit("Zara Khan")
    admin.post(f"/students/{zara['id']}/confirm")
    admin.post(f"/batches/{zara['batch_id']}/generate-roll-numbers")

    amit = admit("Amit Verma")
    admin.post(f"/students/{amit['id']}/confirm")
    res = admin.post(f"/batches/{zara['batch_id']}/generate-roll-numbers")
    assert res.json()["count"] == 1

    zara_after = admin.get(f"/students/{zara['id']}").json()["student"]
    amit_after = admin.get(f"/students/{amit['id']}").json()["student"]

    assert zara_after["roll_no"] == "BT-CSE-2024-001"  # unaffected by the later run
    assert amit_after["roll_no"] == "BT-CSE-2024-002"  # next in line, not re-sorted


def test_generating_roll_numbers_skips_provisional_students(admin: TestClient, admit):
    """A no-show is never confirmed, so a batch-wide generation must not mint a
    roll number for them."""
    joiner = admit("Joined")
    no_show = admit("Never Turned Up")
    admin.post(f"/students/{joiner['id']}/confirm")

    res = admin.post(f"/batches/{joiner['batch_id']}/generate-roll-numbers")
    assert res.json()["count"] == 1

    no_show_after = admin.get(f"/students/{no_show['id']}").json()["student"]
    assert no_show_after["roll_no"] is None


def test_generating_roll_numbers_twice_is_a_no_op_the_second_time(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")

    first = admin.post(f"/batches/{student['batch_id']}/generate-roll-numbers")
    second = admin.post(f"/batches/{student['batch_id']}/generate-roll-numbers")

    assert first.json()["count"] == 1
    assert second.json()["count"] == 0


def test_roll_numbers_are_sequential_within_a_batch(admin: TestClient, admit):
    first = admit("Asha")
    second = admit("Bala")

    admin.post(f"/students/{first['id']}/confirm")
    admin.post(f"/students/{second['id']}/confirm")
    admin.post(f"/batches/{first['batch_id']}/generate-roll-numbers")

    assert admin.get(f"/students/{first['id']}").json()["student"]["roll_no"] == "BT-CSE-2024-001"
    assert admin.get(f"/students/{second['id']}").json()["student"]["roll_no"] == "BT-CSE-2024-002"


def test_a_no_show_never_consumes_a_roll_number(admin: TestClient, admit):
    """The load-bearing reason a no-show never burns a roll number: it is never
    even confirmed, so it never becomes eligible for roll-number generation."""
    no_show = admit("Never Turned Up")
    admin.post(
        f"/students/{no_show['id']}/cancel-admission", json={"reason": "Did not join"}
    )

    joiner = admit("Actually Joined")
    admin.post(f"/students/{joiner['id']}/confirm")
    admin.post(f"/batches/{joiner['batch_id']}/generate-roll-numbers")

    confirmed = admin.get(f"/students/{joiner['id']}").json()["student"]
    assert confirmed["roll_no"] == "BT-CSE-2024-001"


def test_cancelling_an_admission_writes_off_the_unpaid_balance(admin: TestClient, admit):
    """Otherwise a student who never joined sits in the outstanding-dues report
    forever."""
    student = admit()

    res = admin.post(
        f"/students/{student['id']}/cancel-admission", json={"reason": "Did not join"}
    )
    assert res.status_code == 200
    assert res.json()["status"] == "admission_cancelled"

    detail = admin.get(f"/students/{student['id']}").json()
    assert detail["balance"] == 0
    assert detail["total_due"] == 0  # amount_due pulled down to what was collected (nil)


def test_a_write_off_is_audited_with_its_amount(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/cancel-admission", json={"reason": "Did not join"})

    audit = admin.get("/audit-log").json()["items"]
    waived = [a for a in audit if a["action"] == "fee_waived"]

    assert len(waived) == 1
    assert waived[0]["amount"] == 5000
    assert "Written off" in waived[0]["detail"]


def test_a_paid_admission_fee_is_forfeited_on_cancellation(admin: TestClient, admit):
    """The receipt stays ACTIVE and still counts as collection — the college keeps
    the money. Only the *unpaid* remainder is written off."""
    student = admit()
    detail = admin.get(f"/students/{student['id']}").json()
    ledger_id = detail["ledgers"][0]["id"]

    admin.post(
        "/payments",
        json={"lines": [{"ledger_id": ledger_id, "amount_paid": 5000}], "mode": "cash"},
    )
    admin.post(f"/students/{student['id']}/cancel-admission", json={"reason": "Did not join"})

    after = admin.get(f"/students/{student['id']}").json()
    assert after["total_paid"] == 5000  # kept
    assert after["balance"] == 0
    assert after["receipts"][0]["status"] == "active"  # NOT voided

    collections = admin.get("/reports/collections").json()
    assert collections["total"] == 5000  # still counts as money collected


def test_only_a_provisional_admission_can_be_confirmed(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")

    res = admin.post(f"/students/{student['id']}/confirm")

    assert res.status_code == 400
    assert "provisional" in res.json()["detail"]


def test_an_active_student_cannot_have_their_admission_cancelled(admin: TestClient, admit):
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")

    res = admin.post(f"/students/{student['id']}/cancel-admission", json={"reason": "no"})

    assert res.status_code == 400


def test_editing_details_cannot_touch_the_academic_record(admin: TestClient, admit):
    """The whitelist must hold even when the caller pushes fields at it directly."""
    student = admit()
    admin.post(f"/students/{student['id']}/confirm")
    admin.post(f"/batches/{student['batch_id']}/generate-roll-numbers")

    admin.patch(
        f"/students/{student['id']}",
        json={
            "name": "Asha R.",
            "phone": "9876543210",
            # None of these are editable — they move only through a workflow.
            "status": "graduated",
            "roll_no": "HACKED-001",
            "current_semester": 8,
            "batch_id": "some-other-batch",
        },
    )

    after = admin.get(f"/students/{student['id']}").json()["student"]
    assert after["name"] == "Asha R."
    assert after["phone"] == "9876543210"
    assert after["status"] == "active"
    assert after["roll_no"] == "BT-CSE-2024-001"
    assert after["current_semester"] == 1


def test_an_edit_is_audited_with_the_fields_that_changed(admin: TestClient, admit):
    student = admit()
    admin.patch(f"/students/{student['id']}", json={"name": "Asha R.", "phone": "999"})

    audit = admin.get("/audit-log").json()["items"]
    entry = next(a for a in audit if a["action"] == "student_updated")

    assert "Name" in entry["detail"]
    assert "Phone" in entry["detail"]


def test_an_unchanged_edit_writes_no_audit_entry(admin: TestClient, admit):
    student = admit()
    admin.patch(f"/students/{student['id']}", json={"name": student["name"]})

    audit = admin.get("/audit-log").json()["items"]

    assert [a for a in audit if a["action"] == "student_updated"] == []
