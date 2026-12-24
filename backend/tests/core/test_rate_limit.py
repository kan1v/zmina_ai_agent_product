import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import func, select, text, update
from starlette.requests import Request

from app.core.db import engine, session_factory
from app.core.errors import TooManyRequestsError
from app.core.rate_limit import (
    Limit,
    RateLimit,
    client_ip,
    count_attempt,
    delete_expired_limits,
    reset_attempts,
    return_attempt,
)

LIMIT = Limit("test", attempts=3, window=timedelta(minutes=15))


@pytest.fixture(autouse=True)
async def no_attempts() -> None:
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE rate_limits"))


async def attempt(*who: str, limit: Limit = LIMIT) -> bool:
    async with session_factory() as session:
        try:
            await count_attempt(session, limit, *who)
        except TooManyRequestsError:
            return False
        await session.commit()
        return True


async def finish_window() -> None:
    async with session_factory() as session:
        await session.execute(
            update(RateLimit).values(expires_at=func.now() - timedelta(seconds=1))
        )
        await session.commit()


async def test_attempts_over_the_limit_are_refused() -> None:
    assert [await attempt("olena") for _ in range(5)] == [True, True, True, False, False]


async def test_everyone_has_their_own_counter() -> None:
    for _ in range(3):
        await attempt("olena", "1.1.1.1")

    assert await attempt("olena", "2.2.2.2")
    assert await attempt("taras", "1.1.1.1")
    assert await attempt("olena", "1.1.1.1", limit=Limit("other", 3, LIMIT.window))
    assert not await attempt("olena", "1.1.1.1")


async def test_simultaneous_attempts_do_not_slip_through() -> None:
    results = await asyncio.gather(*[attempt("olena") for _ in range(10)])

    assert results.count(True) == 3


async def test_new_window_starts_from_zero() -> None:
    for _ in range(4):
        await attempt("olena")
    await finish_window()

    assert [await attempt("olena") for _ in range(4)] == [True, True, True, False]


async def test_reset_forgets_only_this_person() -> None:
    for _ in range(3):
        await attempt("olena")
        await attempt("taras")

    async with session_factory() as session:
        await reset_attempts(session, LIMIT, "olena")
        await session.commit()

    assert await attempt("olena")
    assert not await attempt("taras")


async def test_returned_attempt_is_not_counted() -> None:
    for _ in range(3):
        await attempt("olena")

    async with session_factory() as session:
        await return_attempt(session, LIMIT, "olena")
        await session.commit()

    assert [await attempt("olena") for _ in range(2)] == [True, False]


async def test_email_and_ip_are_not_stored_openly() -> None:
    await attempt("olena@navushnyk.ua", "1.1.1.1")

    async with session_factory() as session:
        key = (await session.scalars(select(RateLimit.key))).one()
    assert b"olena" not in key
    assert len(key) == 32


async def test_cleanup_keeps_counters_that_still_work() -> None:
    await attempt("olena")
    await finish_window()
    await attempt("taras")

    async with session_factory() as session:
        await delete_expired_limits(session)
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(RateLimit)) == 1


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("203.0.113.7", "203.0.113.7"),
        # Домашній інтернет отримує цілу мережу /64, тож адрес у однієї людини безліч.
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("testclient", "testclient"),
    ],
)
def test_client_ip(address: str, expected: str) -> None:
    assert client_ip(Request({"type": "http", "client": (address, 1)})) == expected
