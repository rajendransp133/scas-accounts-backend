"""The uniform `Page[T]` envelope.

Every list endpoint pages the same way, and the report aggregates (fee-status
summary, collections money totals) always cover the FULL filtered set — a
total that silently shrank to the visible page would misstate the college's
money.
"""

from fastapi.testclient import TestClient

LIST_ENDPOINTS = (
    "/students",
    "/receipts",
    "/misc-receipts",
    "/departments",
    "/teachers",
    "/courses",
    "/batches",
    "/fee-types",
    "/misc-fee-types",
    "/fee-structures",
    "/users",
    "/audit-log",
)


def test_every_list_endpoint_returns_the_envelope(admin: TestClient, academics: dict):
    for path in LIST_ENDPOINTS:
        body = admin.get(path).json()
        assert set(body) == {"items", "total", "page", "page_size"}, path
        assert body["page"] == 1, path
        assert body["page_size"] == 50, path
        assert isinstance(body["items"], list), path
        assert body["total"] >= len(body["items"]), path


def test_page_params_are_validated(admin: TestClient):
    assert admin.get("/students", params={"page_size": 1001}).status_code == 422
    assert admin.get("/students", params={"page_size": 0}).status_code == 422
    assert admin.get("/students", params={"page": 0}).status_code == 422


def test_student_pages_are_disjoint_and_share_one_total(admin: TestClient, admit):
    admit("Anu")
    admit("Banu")
    admit("Charu")

    p1 = admin.get("/students", params={"page": 1, "page_size": 2}).json()
    p2 = admin.get("/students", params={"page": 2, "page_size": 2}).json()

    assert p1["total"] == p2["total"] == 3
    assert [r["name"] for r in p1["items"]] == ["Anu", "Banu"]  # ordered by name
    assert [r["name"] for r in p2["items"]] == ["Charu"]


def test_batches_carry_a_server_computed_student_count(admin: TestClient, admit):
    admit("Anu")
    admit("Banu")

    batch = admin.get("/batches").json()["items"][0]

    assert batch["student_count"] == 2


def test_fee_status_summary_covers_the_full_set_not_the_page(admin: TestClient, admit):
    a = admit("Anu")
    b = admit("Banu")
    admin.post(f"/students/{a['id']}/confirm")
    admin.post(f"/students/{b['id']}/confirm")

    full = admin.get("/reports/fee-status").json()
    paged = admin.get("/reports/fee-status", params={"page_size": 1}).json()

    # The page holds one student's rows; the aggregates cover both students.
    assert paged["total"] == 2
    assert {r["student_name"] for r in paged["rows"]} == {"Anu"}
    assert paged["summary"] == full["summary"]
    assert paged["fee_type_columns"] == full["fee_type_columns"]


def test_collections_money_totals_ignore_the_page(admin: TestClient, admit):
    for name in ("Anu", "Banu"):
        student = admit(name)
        detail = admin.get(f"/students/{student['id']}").json()
        admin.post(
            "/payments",
            json={
                "lines": [{"ledger_id": detail["ledgers"][0]["id"], "amount_paid": 5000}],
                "mode": "cash",
            },
        )

    paged = admin.get("/reports/collections", params={"page_size": 1}).json()

    assert len(paged["rows"]) == 1
    assert paged["total_rows"] == 2
    assert paged["total"] == 10000  # both receipts, not just the visible one
    assert paged["cash_total"] == 10000


def test_collections_summary_aggregates_in_sql(admin: TestClient, admit):
    """The at-a-glance page: headline totals + grouped buckets, no day-book
    download."""
    for name, mode in (("Anu", "cash"), ("Banu", "upi")):
        student = admit(name)
        detail = admin.get(f"/students/{student['id']}").json()
        upi_fields = (
            {"upi_txn_time": "2026-07-13T10:00:00Z", "upi_payee_name": "Banu", "upi_txn_id": "UTR-BANU"}
            if mode == "upi"
            else {}
        )
        res = admin.post(
            "/payments",
            json={
                "lines": [{"ledger_id": detail["ledgers"][0]["id"], "amount_paid": 5000}],
                "mode": mode,
                **upi_fields,
            },
        )
        assert res.status_code == 201, res.text

    body = admin.get("/reports/collections-summary", params={"group_by": "day"}).json()

    assert body["headline"]["today_total"] == 10000
    assert body["headline"]["today_cash"] == 5000
    assert body["headline"]["today_upi"] == 5000
    assert len(body["buckets"]) == 1  # both payments landed today
    bucket = body["buckets"][0]
    assert bucket["receipts"] == 2
    assert bucket["total"] == 10000

    by_batch = admin.get(
        "/reports/collections-summary", params={"group_by": "batch"}
    ).json()["buckets"]
    assert len(by_batch) == 1
    assert "B.Tech CSE" in by_batch[0]["label"]


def test_receipts_page_by_receipt_group_never_splitting_one(admin: TestClient, admit):
    """A page of N receipts, however many fee lines each carries — a multi-line
    receipt must never straddle a page boundary."""
    a = admit("Anu")
    admin.post(f"/students/{a['id']}/confirm")
    detail = admin.get(f"/students/{a['id']}").json()
    # One receipt covering two fee lines...
    lines = [
        {"ledger_id": ledger["id"], "amount_paid": 100} for ledger in detail["ledgers"][:2]
    ]
    admin.post("/payments", json={"lines": lines, "mode": "cash"})
    # ...and a second, single-line receipt.
    admin.post(
        "/payments",
        json={
            "lines": [{"ledger_id": detail["ledgers"][0]["id"], "amount_paid": 50}],
            "mode": "cash",
        },
    )

    page = admin.get("/receipts", params={"page": 2, "page_size": 1}).json()

    assert page["total"] == 2  # receipt groups, not rows
    assert len(page["items"]) == 1
    assert len(page["items"][0]["lines"]) == 2  # the two-line receipt stays whole


def test_the_collections_summary_is_owner_only(accounts: TestClient):
    """Month/year collections are confidential — clerks get /collections-today."""
    assert accounts.get("/reports/collections-summary").status_code == 403


def test_collections_today_totals_today_and_this_week(accounts: TestClient, admit, db):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    student = admit("Weekly")
    accounts.post(f"/students/{student['id']}/confirm")
    ledger = accounts.get(f"/students/{student['id']}").json()["ledgers"][0]
    for amount in (100, 40):
        res = accounts.post(
            "/payments",
            json={"lines": [{"ledger_id": ledger["id"], "amount_paid": amount}], "mode": "cash"},
        )
        assert res.status_code == 201, res.text
    old = accounts.post(
        "/payments",
        json={"lines": [{"ledger_id": ledger["id"], "amount_paid": 7}], "mode": "cash"},
    ).json()["receipt_no"]
    # Push one receipt back a fortnight — outside both today and this week.
    db.execute(
        text("UPDATE receipts SET paid_on = :at WHERE receipt_no = :no"),
        {"at": datetime.now(UTC) - timedelta(days=14), "no": old},
    )
    db.commit()

    accounts.post(
        "/misc-receipts",
        json={"student_id": student["id"], "misc_fee_type_code": "fine", "amount": 25, "mode": "cash"},
    )

    body = accounts.get("/reports/collections-today").json()
    assert body["today"] == {
        "total": 165, "cash": 165, "upi": 0, "fee": 140, "misc": 25, "receipts": 3,
    }
    assert body["week"]["total"] == 165
    assert body["week"]["receipts"] == 3
    assert datetime.fromisoformat(body["week_start"]).weekday() == 0  # a Monday

    # Monday → today, zero-filled; today's row carries the takings.
    days = body["by_day"]
    assert days[0]["date"] == body["week_start"]
    assert days[-1]["date"] == body["today_date"]
    assert days[-1]["total"] == 165
    assert sum(d["total"] for d in days) == 165

    by_type = {(t["kind"], t["label"]): t for t in body["by_type"]}
    assert by_type[("misc", "Fine")]["today"] == 25
    assert sum(t["week"] for t in body["by_type"]) == 165
    assert all(t["kind"] in ("fee", "misc") for t in body["by_type"])
