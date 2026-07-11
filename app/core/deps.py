from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import ApiError
from app.core.security import decode_token
from app.models import User

# auto_error=False so a missing header lands in our own 401 envelope rather than
# Starlette's, keeping every failure shaped the same for the frontend.
bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[Session, Depends(get_db)]


def get_current_user(
    db: DbSession,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> User:
    if creds is None:
        raise ApiError("Not authenticated.", status_code=401)

    payload = decode_token(creds.credentials)
    if payload is None:
        raise ApiError("Session expired. Please sign in again.", status_code=401)

    user = db.get(User, payload.get("sub"))
    if user is None:
        raise ApiError("Session expired. Please sign in again.", status_code=401)
    # A user disabled mid-session must lose access on their next request, not at
    # token expiry — so re-check `active` here rather than trusting the JWT.
    if not user.active:
        raise ApiError("This account is disabled.", status_code=403)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_admin(user: CurrentUser) -> User:
    """Guards fee structure, users, audit log and the progress dashboard. The
    frontend's nav/RoleGuard/ROUTE_ACCESS layers are UX; this is the enforcement."""
    if user.role != "admin":
        raise ApiError("You do not have access to this resource.", status_code=403)
    return user


AdminUser = Annotated[User, Depends(require_admin)]
