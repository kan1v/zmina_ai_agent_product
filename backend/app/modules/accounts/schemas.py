from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr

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


class InviteRequest(BaseModel):
    email: Email


class InviteResponse(BaseModel):
    email: str
    token: str
    expires_at: datetime


class AcceptInviteRequest(BaseModel):
    token: Annotated[SecretStr, Field(min_length=1, max_length=128)]
    name: Line
    password: NewPassword


class MemberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    email: str
    role: Role
    is_active: bool


class UpdateMemberRequest(BaseModel):
    is_active: bool
