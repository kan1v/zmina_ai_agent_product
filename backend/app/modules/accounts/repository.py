from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.modules.accounts.models import Invite, Role, Tenant, User, UserSession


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


async def lock_active_user(session: AsyncSession, user_id: UUID) -> bool:
    """Чи людина в команді саме зараз. До commit() вимкнути її не вийде.

    Без блокування адмін міг би вимкнути людину посеред входу, а нова сесія залишилася б.
    """
    found = await session.scalar(
        select(User.id).where(User.id == user_id, User.is_active).with_for_update(read=True)
    )
    return found is not None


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


async def save_invite(
    session: AsyncSession, tenant_id: UUID, *, email: str, token_hash: bytes, lifetime: timedelta
) -> datetime:
    """Повертає, до якого часу діє запрошення. Попереднє на цю пошту перестає діяти."""
    values = {
        "token_hash": token_hash,
        "expires_at": func.now() + lifetime,
        "created_at": func.now(),
    }
    result = await session.execute(
        insert(Invite)
        .values(tenant_id=tenant_id, email=email, **values)
        .on_conflict_do_update(index_elements=[Invite.tenant_id, Invite.email], set_=values)
        .returning(Invite.expires_at)
    )
    return result.scalar_one()


# Запрошення шукаємо без tenant_id: людина ще не в команді, бізнес указано в самому запрошенні.


async def has_invite(session: AsyncSession, token_hash: bytes) -> bool:
    found = await session.scalar(
        select(Invite.id).where(Invite.token_hash == token_hash, Invite.expires_at > func.now())
    )
    return found is not None


async def take_invite(session: AsyncSession, token_hash: bytes) -> tuple[UUID, str] | None:
    """Видаляє запрошення й повертає бізнес і пошту. З двох одночасних запитів вдасться один."""
    result = await session.execute(
        delete(Invite)
        .where(Invite.token_hash == token_hash, Invite.expires_at > func.now())
        .returning(Invite.tenant_id, Invite.email)
    )
    row = result.one_or_none()
    return (row.tenant_id, row.email) if row else None


async def delete_expired_invites(session: AsyncSession) -> None:
    await session.execute(delete(Invite).where(Invite.expires_at <= func.now()))


async def get_tenant(session: AsyncSession, tenant_id: UUID) -> Tenant:
    return await session.get_one(Tenant, tenant_id)


async def is_member(session: AsyncSession, tenant_id: UUID, email: str) -> bool:
    found = await session.scalar(
        select(User.id).where(User.tenant_id == tenant_id, User.email == email)
    )
    return found is not None


async def list_members(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None, limit: int
) -> list[User]:
    """У порядку додавання: UUID v7 зростають із часом."""
    query = select(User).where(User.tenant_id == tenant_id).order_by(User.id).limit(limit)
    if after is not None:
        query = query.where(User.id > after)
    return list(await session.scalars(query))


async def set_member_active(
    session: AsyncSession, tenant_id: UUID, member_id: UUID, *, is_active: bool
) -> User | None:
    """None, якщо в цьому бізнесі такої людини немає."""
    return await session.scalar(
        update(User)
        .where(User.tenant_id == tenant_id, User.id == member_id)
        .values(is_active=is_active)
        .returning(User)
    )


async def delete_member_sessions(session: AsyncSession, tenant_id: UUID, member_id: UUID) -> None:
    await session.execute(
        delete(UserSession).where(
            UserSession.user_id.in_(
                select(User.id).where(User.tenant_id == tenant_id, User.id == member_id)
            )
        )
    )
