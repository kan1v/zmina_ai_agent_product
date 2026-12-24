from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, OverloadedError, UnauthorizedError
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

_settings = get_settings()

SESSION_LIFETIME = timedelta(days=_settings.session_days)
# Проти підбору пароля до одного акаунта.
LOGIN_LIMIT = Limit(
    "login", attempts=_settings.login_attempts_per_email, window=timedelta(minutes=15)
)
# Проти перебору багатьох акаунтів. Більший, бо за однією адресою може сидіти цілий офіс.
LOGIN_IP_LIMIT = Limit(
    "login_ip", attempts=_settings.login_attempts_per_ip, window=timedelta(minutes=15)
)
REGISTER_LIMIT = Limit(
    "register", attempts=_settings.register_attempts_per_ip, window=timedelta(hours=1)
)
INVITE_LIFETIME = timedelta(days=_settings.invite_days)
# Прийняття показує, чи зайнята пошта. Без ліміту так перебирали б чужі акаунти.
ACCEPT_IP_LIMIT = Limit(
    "accept_invite", attempts=_settings.accept_invite_attempts_per_ip, window=timedelta(hours=1)
)
MEMBERS_PAGE = 100


@asynccontextmanager
async def _overload_is_not_an_attempt(
    session: AsyncSession, *attempts: tuple[Limit, tuple[str, ...]]
) -> AsyncIterator[None]:
    """Якщо сервер перевантажений, людина не винна: повертаємо їй спроби."""
    try:
        yield
    except OverloadedError:
        for limit, who in attempts:
            await return_attempt(session, limit, *who)
        await session.commit()
        raise


async def register(
    session: AsyncSession, *, business_name: str, name: str, email: str, password: str, ip: str
) -> tuple[User, str]:
    """Створює бізнес разом із його адміністратором: або обох, або нікого.

    Повертає користувача й токен його нової сесії.
    """
    await count_attempt(session, REGISTER_LIMIT, ip)
    # Зберігає спробу й звільняє з'єднання з базою на час хешування.
    await session.commit()
    async with _overload_is_not_an_attempt(session, (REGISTER_LIMIT, (ip,))):
        password_hash = await hash_password(password)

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

    async with _overload_is_not_an_attempt(
        session, (LOGIN_IP_LIMIT, (ip,)), (LOGIN_LIMIT, (email, ip))
    ):
        is_right = await verify_password(password, user.password_hash if user else None)
    if user is None or not is_right or not await repository.lock_active_user(session, user.id):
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
    await repository.delete_expired_invites(session)
    await delete_expired_limits(session)
    await session.commit()


async def invite(session: AsyncSession, tenant_id: UUID, *, email: str) -> tuple[str, datetime]:
    """Повертає токен запрошення й час, до якого воно діє."""
    if await repository.is_member(session, tenant_id, email):
        raise ConflictError("already_in_team", "Ця людина вже у вашій команді")
    # Чи зайнята пошта в іншому бізнесі, адміну не кажемо: це чужі дані.
    token = new_token()
    expires_at = await repository.save_invite(
        session, tenant_id, email=email, token_hash=digest(token), lifetime=INVITE_LIFETIME
    )
    await session.commit()
    return token, expires_at


async def accept_invite(
    session: AsyncSession, *, invite_token: str, name: str, password: str, ip: str
) -> tuple[User, str]:
    """Створює менеджера. Повертає його й токен його нової сесії."""
    await count_attempt(session, ACCEPT_IP_LIMIT, ip)
    # Перевіряємо до хешування: вигаданий токен не має навантажувати сервер.
    exists = await repository.has_invite(session, digest(invite_token))
    await session.commit()
    if not exists:
        raise _invite_not_found()
    async with _overload_is_not_an_attempt(session, (ACCEPT_IP_LIMIT, (ip,))):
        password_hash = await hash_password(password)

    # Поки рахували хеш, запрошення могли прийняти або скасувати. Вирішує цей запит.
    taken = await repository.take_invite(session, digest(invite_token))
    if taken is None:
        raise _invite_not_found()
    tenant_id, email = taken
    user = await repository.create_user(
        session, tenant_id, email=email, password_hash=password_hash, name=name, role=Role.MANAGER
    )
    if user is None:
        await session.rollback()
        raise ConflictError(
            "email_taken",
            "Ця пошта вже зайнята в іншому бізнесі. Попросіть запрошення на іншу пошту",
        )

    user.tenant = await repository.get_tenant(session, tenant_id)
    token = await _open_session(session, user)
    await session.commit()
    return user, token


def _invite_not_found() -> NotFoundError:
    return NotFoundError("invite_not_found", "Запрошення недійсне або вже використане")


async def list_members(session: AsyncSession, tenant_id: UUID, *, after: UUID | None) -> list[User]:
    return await repository.list_members(session, tenant_id, after=after, limit=MEMBERS_PAGE)


async def set_member_active(
    session: AsyncSession, admin: User, member_id: UUID, *, is_active: bool
) -> User:
    """Вимикає людину й одразу закриває її сесії або повертає її в команду."""
    if member_id == admin.id and not is_active:
        # Інакше бізнес міг би залишитися без жодного адміна.
        raise ConflictError("cannot_disable_yourself", "Не можна вимкнути самого себе")
    member = await repository.set_member_active(
        session, admin.tenant_id, member_id, is_active=is_active
    )
    if member is None:
        raise NotFoundError("member_not_found", "Такої людини у вашій команді немає")
    if not is_active:
        await repository.delete_member_sessions(session, admin.tenant_id, member_id)
    await session.commit()
    return member
