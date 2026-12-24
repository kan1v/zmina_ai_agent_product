from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.accounts import service
from app.modules.accounts.access import CurrentAdmin
from app.modules.accounts.models import User
from app.modules.accounts.schemas import (
    InviteRequest,
    InviteResponse,
    MemberResponse,
    UpdateMemberRequest,
)

router = APIRouter(prefix="/team", tags=["Команда"])

DbSession = Annotated[AsyncSession, Depends(get_session)]


@router.post("/invites", status_code=status.HTTP_201_CREATED)
async def invite(body: InviteRequest, admin: CurrentAdmin, session: DbSession) -> InviteResponse:
    """Створює запрошення для менеджера. Токен показуємо один раз, адмін надсилає його сам."""
    token, expires_at = await service.invite(session, admin.tenant_id, email=body.email)
    return InviteResponse(email=body.email, token=token, expires_at=expires_at)


@router.get("/members", response_model=list[MemberResponse])
async def list_members(
    admin: CurrentAdmin, session: DbSession, after: UUID | None = None
) -> list[User]:
    """До 100 людей. Щоб отримати наступних, передайте в after id останнього."""
    return await service.list_members(session, admin.tenant_id, after=after)


@router.patch("/members/{member_id}", response_model=MemberResponse)
async def update_member(
    member_id: UUID, body: UpdateMemberRequest, admin: CurrentAdmin, session: DbSession
) -> User:
    """Вимикає людину або повертає її в команду."""
    return await service.set_member_active(session, admin, member_id, is_active=body.is_active)
