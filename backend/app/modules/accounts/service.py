from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, OverloadedError, UnauthorizedError
from app.core.rate_limit import (
    Limit,
    count_attempt,
    delete_expired_limits,
    reset_attempts,
    return_attempt,
)
from app.core.security import digest, hash_password, new_token, verify_password
from app.modules.accounts import repository
from app.modules.accounts.models import Role, User

SESSION_LIFETIME = timedelta(days=14)
# Проти підбору пароля до одного акаунта.
LOGIN_LIMIT = Limit("login", attempts=10, window=timedelta(minutes=15))
# Проти перебору багатьох акаунтів. Більший, бо за однією адресою може сидіти цілий офіс.
LOGIN_IP_LIMIT = Limit("login_ip", attempts=50, window=timedelta(minutes=15))
REGISTER_LIMIT = Limit("register", attempts=10, window=timedelta(hours=1))


async def register(
    session: AsyncSession, *, business_name: str, name: str, email: str, password: str, ip: str
) -> tuple[User, str]:
    """Створює бізнес разом із його адміністратором: або обох, або нікого.

    Повертає користувача й токен його нової сесії.
    """
    await count_attempt(session, REGISTER_LIMIT, ip)
    # Зберігає спробу й звільняє з'єднання з базою на час хешування.
    await session.commit()
    try:
        password_hash = await hash_password(password)
    except OverloadedError:
        await return_attempt(session, REGISTER_LIMIT, ip)
        await session.commit()
        raise

    tenant = await repository.create_tenant(session, name=business_name)
    user = await repository.create_user(
        session, tenant.id, email=email, password_hash=password_hash, name=name, role=Role.ADMIN
    )
    if user is None:
        await session.rollback()
        raise ConflictError("email_taken", "Акаунт із такою поштою вже існує")

    user.tenant = tenant
    token = await _open_session(session, user)
    await session.commit()
    return user, token


async def login(session: AsyncSession, *, email: str, password: str, ip: str) -> tuple[User, str]:
    """Перевіряє пошту й пароль. Повертає користувача й токен його нової сесії."""
    await count_attempt(session, LOGIN_IP_LIMIT, ip)
    await count_attempt(session, LOGIN_LIMIT, email, ip)
    user = await repository.find_user_by_email(session, email)
    # Зберігає спробу й звільняє з'єднання з базою на час хешування.
    await session.commit()

    try:
        is_right = await verify_password(password, user.password_hash if user else None)
    except OverloadedError:
        await return_attempt(session, LOGIN_IP_LIMIT, ip)
        await return_attempt(session, LOGIN_LIMIT, email, ip)
        await session.commit()
        raise
    if user is None or not is_right or not user.is_active:
        # Одна відповідь на всі причини: стороння людина не дізнається, чи є акаунт.
        raise UnauthorizedError("invalid_credentials", "Неправильна пошта або пароль")

    token = await _open_session(session, user)
    await reset_attempts(session, LOGIN_LIMIT, email, ip)
    await session.commit()
    return user, token


async def _open_session(session: AsyncSession, user: User) -> str:
    """Сам токен має лише браузер користувача, у базі залишається його відбиток."""
    token = new_token()
    await repository.create_session(
        session, user.id, token_hash=digest(token), lifetime=SESSION_LIFETIME
    )
    return token


async def find_user_by_token(session: AsyncSession, token: str) -> User | None:
    """None, якщо сесії немає, вона прострочена або людину вимкнено."""
    return await repository.find_user_by_session(session, digest(token))


async def logout(session: AsyncSession, token: str) -> None:
    await repository.delete_session(session, digest(token))
    await session.commit()


async def delete_expired(session: AsyncSession) -> None:
    await repository.delete_expired_sessions(session)
    await delete_expired_limits(session)
    await session.commit()
