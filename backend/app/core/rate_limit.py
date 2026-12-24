from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Annotated

from fastapi import Depends
from sqlalchemy import DateTime, LargeBinary, case, delete, func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column
from starlette.requests import Request

from app.core.db import Base
from app.core.errors import TooManyRequestsError
from app.core.security import digest


class RateLimit(Base):
    """Лічильник спроб. Лежить у базі, тому спільний для всіх копій API."""

    __tablename__ = "rate_limits"

    # Відбиток замість самої пошти й IP: персональні дані тут не потрібні.
    key: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    attempts: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


@dataclass(frozen=True)
class Limit:
    name: str
    attempts: int
    window: timedelta

    def key(self, who: tuple[str, ...]) -> bytes:
        return digest("\n".join((self.name, *who)))


async def count_attempt(session: AsyncSession, limit: Limit, *who: str) -> None:
    """Рахує спробу. Якщо їх забагато, викидає TooManyRequestsError.

    Лічильник збільшує один запит до бази, тому одночасні спроби не проскочать повз ліміт.
    Викликайте до самої дії, а commit() робіть одразу: інакше невдача скасує й підрахунок.
    """
    row = insert(RateLimit).values(
        key=limit.key(who), attempts=1, expires_at=func.now() + limit.window
    )
    is_over = RateLimit.expires_at <= func.now()
    attempts = await session.scalar(
        row.on_conflict_do_update(
            index_elements=[RateLimit.key],
            set_={
                "attempts": case((is_over, 1), else_=RateLimit.attempts + 1),
                "expires_at": case((is_over, row.excluded.expires_at), else_=RateLimit.expires_at),
            },
        ).returning(RateLimit.attempts)
    )
    if attempts is None or attempts > limit.attempts:
        raise TooManyRequestsError("too_many_attempts", "Забагато спроб. Спробуйте пізніше")


async def return_attempt(session: AsyncSession, limit: Limit, *who: str) -> None:
    """Повертає одну спробу, якщо відмовили не через людину, а через перевантаження."""
    await session.execute(
        update(RateLimit)
        .where(RateLimit.key == limit.key(who), RateLimit.attempts > 0)
        .values(attempts=RateLimit.attempts - 1)
    )


async def reset_attempts(session: AsyncSession, limit: Limit, *who: str) -> None:
    await session.execute(delete(RateLimit).where(RateLimit.key == limit.key(who)))


async def delete_expired_limits(session: AsyncSession) -> None:
    await session.execute(delete(RateLimit).where(RateLimit.expires_at <= func.now()))


def client_ip(request: Request) -> str:
    """Адреса, за якою рахуємо спроби.

    В IPv6 одна людина має цілу мережу /64 і могла б щоразу брати нову адресу,
    тому рахуємо мережу.
    """
    host = request.client.host if request.client else ""
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ip_network((address, 64), strict=False).network_address)
    return host


ClientIP = Annotated[str, Depends(client_ip)]
