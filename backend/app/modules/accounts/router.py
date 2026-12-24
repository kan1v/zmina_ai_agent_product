from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.accounts import service
from app.modules.accounts.models import User
from app.modules.accounts.schemas import RegisterRequest, UserResponse

router = APIRouter(prefix="/auth", tags=["Акаунт"])


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserResponse)
async def register(
    body: RegisterRequest, session: Annotated[AsyncSession, Depends(get_session)]
) -> User:
    """Реєструє бізнес і його адміністратора."""
    return await service.register(
        session,
        business_name=body.business_name,
        name=body.name,
        email=body.email,
        password=body.password.get_secret_value(),
    )
