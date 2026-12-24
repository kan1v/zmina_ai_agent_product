from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.fields import Email, Line, NewPassword, Password
from app.modules.accounts.models import Role


class RegisterRequest(BaseModel):
    business_name: Line
    name: Line
    email: Email
    password: NewPassword


class LoginRequest(BaseModel):
    email: Email
    password: Password


class TenantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: str
    role: Role
    tenant: TenantResponse
