from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.accounts.models import Role, Tenant, User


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
