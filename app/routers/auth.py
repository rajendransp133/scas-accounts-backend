from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import CurrentUser, DbSession
from app.core.errors import ApiError
from app.core.security import create_token, verify_password
from app.models import User
from app.schemas.auth import LoginRequest, LoginResponse, SessionUser

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, db: DbSession) -> LoginResponse:
    user = db.execute(
        select(User).where(User.username == body.username)
    ).scalar_one_or_none()

    # One message for "no such user" and "wrong password" — telling them apart
    # would let anyone enumerate valid usernames.
    if user is None or not verify_password(body.password, user.password_hash):
        raise ApiError("Invalid username or password.", status_code=401)
    if not user.active:
        raise ApiError("This account is disabled.", status_code=403)

    return LoginResponse(
        token=create_token(user.id, user.role),
        user=SessionUser.model_validate(user),
    )


@router.get("/me", response_model=SessionUser)
def me(user: CurrentUser) -> SessionUser:
    """Revalidates the stored token on app boot, so a stale or revoked session
    fails at startup instead of on the first mutation."""
    return SessionUser.model_validate(user)
