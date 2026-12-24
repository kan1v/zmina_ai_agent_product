from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.modules.accounts.models import Role, Tenant, User, UserSession


async def create_tenant(session: AsyncSession, *, name: str) -> Tenant:
    tenant = Tenant(name=name)
    session.add(tenant)
    await session.flush()
    return tenant


async def create_user(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    email: str,
    password_hash: str,
    name: str,
    role: Role,
) -> User | None:
    """Повертає None, якщо пошта вже зайнята.

    Перевіряє сама база під час вставки. Окремий запит «чи є така пошта» не захистив би
    від двох одночасних реєстрацій.
    """
    return await session.scalar(
        insert(User)
        .values(tenant_id=tenant_id, email=email, password_hash=password_hash, name=name, role=role)
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User)
    )


# Функції нижче працюють без tenant_id: вхід і сесія якраз і з'ясовують, чий це запит.


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(
        select(User).where(User.email == email).options(joinedload(User.tenant))
    )


async def find_user_by_session(session: AsyncSession, token_hash: bytes) -> User | None:
    return await session.scalar(
        select(User)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.token_hash == token_hash,
            UserSession.expires_at > func.now(),
            User.is_active,
        )
        .options(joinedload(User.tenant))
    )


async def create_session(
    session: AsyncSession, user_id: UUID, *, token_hash: bytes, lifetime: timedelta
) -> None:
    await session.execute(
        insert(UserSession).values(
            user_id=user_id, token_hash=token_hash, expires_at=func.now() + lifetime
        )
    )


async def delete_session(session: AsyncSession, token_hash: bytes) -> None:
    await session.execute(delete(UserSession).where(UserSession.token_hash == token_hash))


async def delete_expired_sessions(session: AsyncSession) -> None:
    await session.execute(delete(UserSession).where(UserSession.expires_at <= func.now()))
