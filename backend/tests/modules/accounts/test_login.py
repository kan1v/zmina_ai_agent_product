import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select, update

from app.core import security
from app.core.config import get_settings
from app.core.db import session_factory
from app.core.security import digest
from app.modules.accounts.models import User, UserSession
from tests.modules.accounts.test_register import FORM

LOGIN = {"email": FORM["email"], "password": FORM["password"]}


async def count_sessions() -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(UserSession)) or 0


async def register_and_forget_cookie(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    client.cookies.clear()


async def wrong_password(client: AsyncClient) -> Response:
    return await client.post("/auth/login", json=LOGIN | {"password": "не той пароль"})


async def test_login_opens_a_session(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)
    assert (await client.get("/auth/me")).status_code == 401

    response = await client.post("/auth/login", json=LOGIN)

    assert response.status_code == 200
    assert response.json()["email"] == "olena@navushnyk.ua"
    me = await client.get("/auth/me")
    assert me.status_code == 200
    assert me.json() == response.json()
    assert me.json()["tenant"]["name"] == "Навушник"


async def test_email_letter_case_does_not_matter(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)

    response = await client.post("/auth/login", json=LOGIN | {"email": "Olena@NAVUSHNYK.ua"})

    assert response.status_code == 200


async def test_registration_signs_the_person_in(client: AsyncClient) -> None:
    registered = await client.post("/auth/register", json=FORM)

    assert (await client.get("/auth/me")).json() == registered.json()


async def test_cookie_is_closed_to_scripts_and_foreign_sites(
    app: FastAPI, client: AsyncClient
) -> None:
    production = get_settings().model_copy(update={"environment": "production"})
    app.dependency_overrides[get_settings] = lambda: production

    cookie = (await client.post("/auth/register", json=FORM)).headers["set-cookie"].lower()

    assert cookie.startswith("session=")
    parts = set(cookie.split("; ")[1:])
    assert parts == {"httponly", "secure", "samesite=lax", "path=/", f"max-age={14 * 24 * 3600}"}


async def test_database_keeps_only_the_digest_of_the_token(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)

    async with session_factory() as session:
        saved = (await session.scalars(select(UserSession))).one()
    assert saved.token_hash == digest(client.cookies["session"])
    # Обидва часи поставила база: годинник комп'ютера може трохи відрізнятися.
    assert saved.expires_at - saved.created_at == timedelta(days=14)


async def test_wrong_email_and_wrong_password_look_the_same(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)

    unknown = await client.post("/auth/login", json=LOGIN | {"email": "nobody@navushnyk.ua"})
    wrong = await wrong_password(client)

    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["error"] | {"request_id": ""} == wrong.json()["error"] | {
        "request_id": ""
    }
    assert "set-cookie" not in wrong.headers
    assert await count_sessions() == 1  # лише та, що відкрилася під час реєстрації


async def test_disabled_person_cannot_login_and_loses_open_session(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    async with session_factory() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()

    assert (await client.get("/auth/me")).status_code == 401
    response = await client.post("/auth/login", json=LOGIN)
    assert response.json()["error"]["code"] == "invalid_credentials"


async def test_logout_kills_the_session_itself(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    stolen = client.cookies["session"]

    response = await client.post("/auth/logout")

    assert response.status_code == 204
    assert "session" not in client.cookies
    assert await count_sessions() == 0
    client.cookies.set("session", stolen)
    assert (await client.get("/auth/me")).status_code == 401


async def test_logout_closes_only_this_device(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    phone = client.cookies["session"]
    client.cookies.clear()
    await client.post("/auth/login", json=LOGIN)
    await client.post("/auth/logout")

    client.cookies.set("session", phone)
    assert (await client.get("/auth/me")).status_code == 200


async def test_logout_without_a_session_is_fine(client: AsyncClient) -> None:
    assert (await client.post("/auth/logout")).status_code == 204


async def test_expired_session_does_not_work(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    async with session_factory() as session:
        await session.execute(update(UserSession).values(expires_at=func.now()))
        await session.commit()

    assert (await client.get("/auth/me")).status_code == 401


@pytest.mark.parametrize("token", ["", "вигаданий".encode().decode("latin-1"), "a" * 5000])
async def test_made_up_token_does_not_work(client: AsyncClient, token: str) -> None:
    response = await client.get(
        "/auth/me", headers={b"Cookie": f"session={token}".encode("latin-1")}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_signed_in"


async def test_ten_failures_block_even_the_right_password(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)

    failures = [(await wrong_password(client)).status_code for _ in range(10)]
    blocked = await client.post("/auth/login", json=LOGIN)

    assert failures == [401] * 10
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "too_many_attempts"


async def test_simultaneous_guesses_do_not_bypass_the_limit(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)

    responses = await asyncio.gather(*[wrong_password(client) for _ in range(15)])

    assert sorted(response.status_code for response in responses) == [401] * 10 + [429] * 5


async def test_successful_login_clears_the_failures(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)
    for _ in range(9):
        await wrong_password(client)

    assert (await client.post("/auth/login", json=LOGIN)).status_code == 200
    assert (await wrong_password(client)).status_code == 401


async def test_attacker_does_not_block_the_owner_on_another_address(
    app: FastAPI, client: AsyncClient
) -> None:
    await register_and_forget_cookie(client)
    for _ in range(11):
        await wrong_password(client)

    transport = ASGITransport(app=app, client=("203.0.113.7", 1))
    async with AsyncClient(transport=transport, base_url="http://test") as owner:
        assert (await owner.post("/auth/login", json=LOGIN)).status_code == 200


async def test_registrations_from_one_address_are_limited(client: AsyncClient) -> None:
    codes = [
        (await client.post("/auth/register", json=FORM | {"email": f"o{i}@shop.ua"})).status_code
        for i in range(11)
    ]

    assert codes == [201] * 10 + [429]


async def test_guessing_many_accounts_from_one_address_is_limited(client: AsyncClient) -> None:
    # Інакше одна людина з вигаданими адресами зайняла б усю чергу на хешування.
    responses = await asyncio.gather(
        *[client.post("/auth/login", json=LOGIN | {"email": f"o{i}@shop.ua"}) for i in range(20)]
    )
    responses += [
        await client.post("/auth/login", json=LOGIN | {"email": f"p{i}@shop.ua"}) for i in range(31)
    ]

    assert [response.status_code for response in responses] == [401] * 50 + [429]


@contextmanager
def full_hashing_queue() -> Iterator[None]:
    for _ in range(security.MAX_HASHES):
        assert security._places.acquire(blocking=False)
    try:
        yield
    finally:
        security._places.release(security.MAX_HASHES)


async def test_overloaded_server_refuses_at_once_and_does_not_blame_the_person(
    client: AsyncClient,
) -> None:
    await register_and_forget_cookie(client)
    newcomer = FORM | {"email": "ira@kvity.ua"}

    with full_hashing_queue():
        async with asyncio.timeout(2):
            # Більше за кожен із лімітів: 10 на пошту й 50 на адресу.
            logins = [await client.post("/auth/login", json=LOGIN) for _ in range(51)]
            registrations = [await client.post("/auth/register", json=newcomer) for _ in range(12)]

    assert {response.status_code for response in logins + registrations} == {503}
    assert logins[0].json()["error"]["code"] == "overloaded"
    assert (await client.post("/auth/login", json=LOGIN)).status_code == 200
    assert (await client.post("/auth/register", json=newcomer)).status_code == 201


async def test_foreign_site_cannot_log_a_person_in(client: AsyncClient) -> None:
    await register_and_forget_cookie(client)

    response = await client.post(
        "/auth/login", json=LOGIN, headers={"Origin": "https://evil.example"}
    )

    assert response.status_code == 403
    assert "set-cookie" not in response.headers
