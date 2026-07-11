from pydantic import BaseModel

from app.schemas.common import ORMModel, Role


class LoginRequest(BaseModel):
    username: str
    password: str


class SessionUser(ORMModel):
    id: str
    username: str
    name: str
    role: Role


class LoginResponse(BaseModel):
    token: str
    user: SessionUser
