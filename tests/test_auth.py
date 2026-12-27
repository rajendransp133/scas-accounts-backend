from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import User
from tests.conftest import _make_user


def test_login_returns_token_and_user(client: TestClient, db: Session):
    _make_user(db, "owner", "pw12345", "admin")

    res = client.post("/auth/login", json={"username": "owner", "password": "pw12345"})

    assert res.status_code == 200
    body = res.json()
    assert body["token"]
    assert body["user"]["username"] == "owner"
    assert body["user"]["role"] == "admin"
    # The password must never come back out, hashed or otherwise.
    assert "password" not in body["user"]
    assert "password_hash" not in body["user"]


def test_password_is_hashed_at_rest(client: TestClient, db: Session):
    _make_user(db, "owner", "pw12345", "admin")
    stored = db.execute(select(User).where(User.username == "owner")).scalar_one()

    assert stored.password_hash != "pw12345"
    assert stored.password_hash.startswith("$2b$")


def test_wrong_password_is_rejected(client: TestClient, db: Session):
    _make_user(db, "owner", "pw12345", "admin")

    res = client.post("/auth/login", json={"username": "owner", "password": "nope"})

    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid username or password."


def test_unknown_user_is_indistinguishable_from_a_wrong_password(client: TestClient):
    res = client.post("/auth/login", json={"username": "ghost", "password": "nope"})

    assert res.status_code == 401
    # Same message as a wrong password — otherwise usernames can be enumerated.
    assert res.json()["detail"] == "Invalid username or password."


def test_disabled_account_cannot_log_in(client: TestClient, db: Session):
    user = _make_user(db, "owner", "pw12345", "admin")
    user.active = False
    db.commit()

    res = client.post("/auth/login", json={"username": "owner", "password": "pw12345"})

    assert res.status_code == 403
    assert res.json()["detail"] == "This account is disabled."


def test_protected_route_needs_a_token(client: TestClient):
    assert client.get("/students").status_code == 401


def test_garbage_token_is_rejected(client: TestClient):
    client.headers.update({"Authorization": "Bearer not-a-real-jwt"})
    assert client.get("/students").status_code == 401


def test_me_round_trips_the_session(admin: TestClient):
    res = admin.get("/auth/me")

    assert res.status_code == 200
    assert res.json()["role"] == "admin"


# --- RBAC: the four owner-only areas -------------------------------------

OWNER_ONLY = ["/fee-structures", "/users", "/audit-log", "/progress"]


def test_accounts_role_is_blocked_from_owner_only_areas(accounts: TestClient):
    for path in OWNER_ONLY:
        res = accounts.get(path)
        assert res.status_code == 403, f"{path} should be owner-only, got {res.status_code}"


def test_admin_reaches_owner_only_areas(admin: TestClient):
    for path in OWNER_ONLY:
        assert admin.get(path).status_code == 200, path


def test_accounts_role_runs_operations(accounts: TestClient):
    """Accounts staff run admissions and fees end to end — they must NOT be locked
    out of the operational pages just because they cannot configure fees."""
    for path in ["/students", "/receipts", "/reports/collections", "/reports/fee-status"]:
        assert accounts.get(path).status_code == 200, path


def test_accounts_cannot_write_fee_structures(accounts: TestClient):
    res = accounts.post(
        "/fee-structures",
        json={
            "course_id": "whatever",
            "applicable_batch_id": None,
            "semester_number": 1,
            "fee_type": "tuition",
            "amount": 1,
        },
    )
    assert res.status_code == 403


def test_a_user_disabled_mid_session_loses_access_immediately(
    admin: TestClient, client: TestClient, db: Session
):
    """Their JWT is still cryptographically valid — access must be revoked on the
    strength of the DB flag, not left live until the token expires."""
    assert admin.get("/students").status_code == 200

    user = db.execute(select(User).where(User.username == "owner")).scalar_one()
    user.active = False
    db.commit()

    assert admin.get("/students").status_code == 403
