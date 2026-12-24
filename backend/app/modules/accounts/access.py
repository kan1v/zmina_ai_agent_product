"""Хто надсилає запит і що йому дозволено.

Єдиний, крім service, файл модуля, відкритий для інших: його беруть їхні router.

    @router.get("/documents")
    async def list_documents(user: CurrentUser): ...
"""

from typing import Annotated

from fastapi import Depends, Response
from fastapi.security import APIKeyCookie
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.contextvars import bind_contextvars

from app.core.config import Settings
from app.core.db import get_session
from app.core.errors import ForbiddenError, UnauthorizedError
from app.modules.accounts import service
from app.modules.accounts.models import Role, User

COOKIE = "session"

SessionToken = Annotated[str | None, Depends(APIKeyCookie(name=COOKIE, auto_error=False))]


def set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(service.SESSION_LIFETIME.total_seconds()),
        httponly=True,  # скрипти на сторінці не бачать токена
        secure=not settings.is_local,  # лише HTTPS; локально його немає
        samesite="lax",  # чужий сайт не додасть cookie до свого POST
    )


async def current_user(
    session: Annotated[AsyncSession, Depends(get_session)], token: SessionToken
) -> User:
    user = await service.find_user_by_token(session, token) if token else None
    if user is None:
        raise UnauthorizedError("not_signed_in", "Увійдіть в акаунт")
    # Далі кожен рядок логу цього запиту знає, чий він.
    bind_contextvars(tenant_id=str(user.tenant_id), user_id=str(user.id))
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def require_admin(user: CurrentUser) -> User:
    if user.role != Role.ADMIN:
        raise ForbiddenError("admin_only", "Це може зробити лише адміністратор")
    return user


CurrentAdmin = Annotated[User, Depends(require_admin)]
