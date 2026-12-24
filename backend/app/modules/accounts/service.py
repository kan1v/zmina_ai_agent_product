from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError
from app.core.security import hash_password
from app.modules.accounts import repository
from app.modules.accounts.models import Role, User


async def register(
    session: AsyncSession, *, business_name: str, name: str, email: str, password: str
) -> User:
    """Створює бізнес разом із його адміністратором: або обох, або нікого."""
    # Хеш рахуємо до першого запиту, щоб не тримати з'єднання з базою зайнятим.
    password_hash = await hash_password(password)

    tenant = await repository.create_tenant(session, name=business_name)
    user = await repository.create_user(
        session, tenant.id, email=email, password_hash=password_hash, name=name, role=Role.ADMIN
    )
    if user is None:
        await session.rollback()
        raise ConflictError("email_taken", "Акаунт із такою поштою вже існує")

    user.tenant = tenant
    await session.commit()
    return user
