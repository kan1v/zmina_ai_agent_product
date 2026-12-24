from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.rate_limit import ClientIP
from app.modules.accounts import service
from app.modules.accounts.access import COOKIE, CurrentUser, SessionToken, set_session_cookie
from app.modules.accounts.models import User
from app.modules.accounts.schemas import (
    AcceptInviteRequest,
    LoginRequest,
    RegisterRequest,
    UserResponse,
)

router = APIRouter(prefix="/auth", tags=["Акаунт"])

DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserResponse)
async def register(
    body: RegisterRequest,
    response: Response,
    session: DbSession,
    settings: AppSettings,
    ip: ClientIP,
) -> User:
    """Реєструє бізнес і його адміністратора. Він одразу входить в акаунт."""
    user, token = await service.register(
        session,
        business_name=body.business_name,
        name=body.name,
        email=body.email,
        password=body.password.get_secret_value(),
        ip=ip,
    )
    set_session_cookie(response, token, settings)
    return user


@router.post("/login", response_model=UserResponse)
async def login(
    body: LoginRequest,
    response: Response,
    session: DbSession,
    settings: AppSettings,
    ip: ClientIP,
) -> User:
    user, token = await service.login(
        session, email=body.email, password=body.password.get_secret_value(), ip=ip
    )
    set_session_cookie(response, token, settings)
    return user


@router.post("/invites/accept", status_code=status.HTTP_201_CREATED, response_model=UserResponse)
async def accept_invite(
    body: AcceptInviteRequest,
    response: Response,
    session: DbSession,
    settings: AppSettings,
    ip: ClientIP,
) -> User:
    """Запрошена людина стає менеджером і одразу входить в акаунт."""
    user, token = await service.accept_invite(
        session,
        invite_token=body.token.get_secret_value(),
        name=body.name,
        password=body.password.get_secret_value(),
        ip=ip,
    )
    set_session_cookie(response, token, settings)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response, session: DbSession, token: SessionToken) -> None:
    """Закриває сесію лише на цьому пристрої."""
    if token:
        await service.logout(session, token)
    response.delete_cookie(COOKIE)


@router.get("/me", response_model=UserResponse)
async def me(user: CurrentUser) -> User:
    """Хто зараз увійшов."""
    return user
