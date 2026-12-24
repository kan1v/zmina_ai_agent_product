import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, insert, select, update

from app.core.db import session_factory
from app.core.security import digest, verify_password
from app.modules.accounts import service
from app.modules.accounts.models import Invite, Role, User, UserSession
from tests.modules.accounts.test_login import full_hashing_queue
from tests.modules.accounts.test_register import FORM

TARAS = {"email": "taras@navushnyk.ua", "password": "диня-2026"}

type NewDevice = Callable[[], AsyncClient]


@pytest_asyncio.fixture
async def device(app: FastAPI) -> AsyncIterator[NewDevice]:
    """Окремий браузер зі своїми cookie."""
    opened: list[AsyncClient] = []

    def new_device() -> AsyncClient:
        opened.append(AsyncClient(transport=ASGITransport(app=app), base_url="http://test"))
        return opened[-1]

    yield new_device
    for client in opened:
        await client.aclose()


@pytest_asyncio.fixture
async def admin(client: AsyncClient) -> AsyncClient:
    await client.post("/auth/register", json=FORM)
    return client


async def invite(admin: AsyncClient, email: str = TARAS["email"]) -> str:
    response = await admin.post("/team/invites", json={"email": email})
    assert response.status_code == 201
    return str(response.json()["token"])


async def accept(client: AsyncClient, token: str, /, **changes: Any) -> Response:
    form = {"token": token, "name": "Тарас", "password": TARAS["password"]} | changes
    return await client.post("/auth/invites/accept", json=form)


async def join(admin: AsyncClient, client: AsyncClient) -> str:
    """Тарас приймає запрошення. Повертає його id."""
    response = await accept(client, await invite(admin))
    assert response.status_code == 201
    return str(response.json()["id"])


async def test_invited_person_becomes_a_manager_and_is_signed_in(
    admin: AsyncClient, device: NewDevice
) -> None:
    taras = device()

    response = await accept(taras, await invite(admin))

    assert response.status_code == 201
    me = (await taras.get("/auth/me")).json()
    assert me == response.json()
    assert (me["name"], me["email"], me["role"]) == ("Тарас", "taras@navushnyk.ua", "manager")
    assert me["tenant"] == (await admin.get("/auth/me")).json()["tenant"]
    assert (await device().post("/auth/login", json=TARAS)).status_code == 200


async def test_invite_lives_three_days_and_only_its_digest_is_saved(admin: AsyncClient) -> None:
    response = await admin.post("/team/invites", json={"email": "Taras@NAVUSHNYK.ua"})

    async with session_factory() as session:
        saved = (await session.scalars(select(Invite))).one()
    assert saved.email == response.json()["email"] == "taras@navushnyk.ua"
    assert saved.token_hash == digest(response.json()["token"])
    assert saved.expires_at - saved.created_at == timedelta(days=3)


async def test_invite_works_once(admin: AsyncClient, device: NewDevice) -> None:
    token = await invite(admin)
    await accept(device(), token)

    response = await accept(device(), token)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "invite_not_found"


async def test_simultaneous_accepts_create_one_manager(
    admin: AsyncClient, device: NewDevice
) -> None:
    token = await invite(admin)

    responses = await asyncio.gather(*[accept(device(), token) for _ in range(5)])

    assert sorted(response.status_code for response in responses) == [201, 404, 404, 404, 404]
    assert len((await admin.get("/team/members")).json()) == 2


async def test_expired_invite_does_not_work(admin: AsyncClient, device: NewDevice) -> None:
    token = await invite(admin)
    async with session_factory() as session:
        await session.execute(update(Invite).values(expires_at=func.now()))
        await session.commit()

    assert (await accept(device(), token)).status_code == 404


async def test_new_invite_cancels_the_previous_one(admin: AsyncClient, device: NewDevice) -> None:
    old, new = await invite(admin), await invite(admin)

    assert (await accept(device(), old)).status_code == 404
    assert (await accept(device(), new)).status_code == 201


async def test_made_up_token_is_refused_before_hashing(device: NewDevice) -> None:
    with full_hashing_queue():
        response = await accept(device(), "вигаданий")

    assert response.status_code == 404


async def test_overload_does_not_spend_the_invite(admin: AsyncClient, device: NewDevice) -> None:
    token = await invite(admin)

    with full_hashing_queue():
        codes = {(await accept(device(), token)).status_code for _ in range(21)}

    assert codes == {503}
    assert (await accept(device(), token)).status_code == 201


async def test_accepts_from_one_address_are_limited(device: NewDevice) -> None:
    client = device()

    codes = [(await accept(client, "вигаданий")).status_code for _ in range(21)]

    assert codes == [404] * 20 + [429]


async def test_person_cannot_choose_role_email_or_business(
    admin: AsyncClient, device: NewDevice
) -> None:
    response = await accept(
        device(),
        await invite(admin),
        role="admin",
        email="other@shop.ua",
        tenant_id=str(uuid4()),
    )

    user = response.json()
    assert (user["role"], user["email"]) == ("manager", "taras@navushnyk.ua")
    assert user["tenant"]["name"] == "Навушник"


@pytest.mark.parametrize(
    ("field", "value"), [("token", ""), ("token", "a" * 129), ("name", " "), ("password", "диня")]
)
async def test_bad_field_does_not_spend_the_invite(
    admin: AsyncClient, device: NewDevice, field: str, value: str
) -> None:
    token = await invite(admin)

    response = await accept(device(), token, **{field: value})

    assert response.status_code == 422
    assert [item["field"] for item in response.json()["error"]["fields"]] == [field]
    assert (await accept(device(), token)).status_code == 201


async def test_member_cannot_be_invited_again(admin: AsyncClient, device: NewDevice) -> None:
    await join(admin, device())

    for email in (TARAS["email"], FORM["email"]):
        response = await admin.post("/team/invites", json={"email": email})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "already_in_team"


async def test_only_the_person_learns_that_the_email_is_taken_elsewhere(
    admin: AsyncClient, device: NewDevice
) -> None:
    await device().post("/auth/register", json=FORM | {"email": "ira@kvity.ua"})

    token = await invite(admin, "ira@kvity.ua")
    response = await accept(device(), token)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"
    assert "іншу пошту" in response.json()["error"]["message"]  # людина знає, що робити
    assert "set-cookie" not in response.headers
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Invite)) == 1


async def test_admin_sees_the_team(admin: AsyncClient, device: NewDevice) -> None:
    taras_id = await join(admin, device())

    members = (await admin.get("/team/members")).json()

    assert [member["name"] for member in members] == ["Олена Коваль", "Тарас"]
    assert members[1] == {
        "id": taras_id,
        "name": "Тарас",
        "email": "taras@navushnyk.ua",
        "role": "manager",
        "is_active": True,
    }


async def test_long_list_comes_in_parts(admin: AsyncClient) -> None:
    tenant_id = (await admin.get("/auth/me")).json()["tenant"]["id"]
    async with session_factory() as session:
        for number in range(104):
            await session.execute(
                insert(User).values(
                    tenant_id=tenant_id,
                    email=f"m{number}@navushnyk.ua",
                    password_hash="-",
                    name=f"Менеджер {number}",
                    role=Role.MANAGER,
                )
            )
        await session.commit()

    first = (await admin.get("/team/members")).json()
    second = (await admin.get("/team/members", params={"after": first[-1]["id"]})).json()

    assert (len(first), len(second)) == (100, 5)
    assert len({member["id"] for member in first + second}) == 105


async def test_disabled_manager_loses_access_at_once(admin: AsyncClient, device: NewDevice) -> None:
    taras = device()
    taras_id = await join(admin, taras)

    response = await admin.patch(f"/team/members/{taras_id}", json={"is_active": False})

    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert (await taras.get("/auth/me")).status_code == 401
    assert (await taras.post("/auth/login", json=TARAS)).status_code == 401
    assert (await admin.get("/auth/me")).status_code == 200


async def test_returned_manager_signs_in_again_but_old_sessions_stay_closed(
    admin: AsyncClient, device: NewDevice
) -> None:
    taras = device()
    taras_id = await join(admin, taras)
    await admin.patch(f"/team/members/{taras_id}", json={"is_active": False})

    response = await admin.patch(f"/team/members/{taras_id}", json={"is_active": True})

    assert response.json()["is_active"] is True
    assert (await taras.get("/auth/me")).status_code == 401
    assert (await taras.post("/auth/login", json=TARAS)).status_code == 200


async def test_manager_disabled_in_the_middle_of_login_stays_outside(
    admin: AsyncClient, device: NewDevice, monkeypatch: pytest.MonkeyPatch
) -> None:
    taras_id = await join(admin, device())

    async def verify_while_admin_disables(password: str, password_hash: str | None) -> bool:
        await admin.patch(f"/team/members/{taras_id}", json={"is_active": False})
        return await verify_password(password, password_hash)

    monkeypatch.setattr(service, "verify_password", verify_while_admin_disables)

    # Інакше залишилася б сесія, яка ожила б після повернення людини.
    assert (await device().post("/auth/login", json=TARAS)).status_code == 401


async def test_admin_cannot_disable_themselves(admin: AsyncClient) -> None:
    my_id = (await admin.get("/auth/me")).json()["id"]

    response = await admin.patch(f"/team/members/{my_id}", json={"is_active": False})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cannot_disable_yourself"
    assert (await admin.get("/auth/me")).status_code == 200


async def test_admin_does_not_see_or_touch_a_foreign_team(
    admin: AsyncClient, device: NewDevice
) -> None:
    taras = device()
    taras_id = await join(admin, taras)
    stranger = device()
    await stranger.post("/auth/register", json=FORM | {"email": "ira@kvity.ua", "name": "Іра"})

    assert [m["name"] for m in (await stranger.get("/team/members")).json()] == ["Іра"]
    for is_active in (True, False):
        foreign = await stranger.patch(f"/team/members/{taras_id}", json={"is_active": is_active})
        missing = await stranger.patch(f"/team/members/{uuid4()}", json={"is_active": is_active})
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["error"]["code"] == missing.json()["error"]["code"]
    assert (await taras.get("/auth/me")).status_code == 200


async def test_same_person_can_be_invited_by_two_businesses(
    admin: AsyncClient, device: NewDevice
) -> None:
    other = device()
    await other.post("/auth/register", json=FORM | {"email": "ira@kvity.ua"})
    ours = await invite(admin)
    await invite(other)

    # Запрошення іншого бізнесу не скасовує нашого.
    response = await accept(device(), ours)

    assert response.status_code == 201
    assert response.json()["tenant"] == (await admin.get("/auth/me")).json()["tenant"]


@pytest.mark.parametrize("who", ["manager", "stranger"])
async def test_only_admin_manages_the_team(admin: AsyncClient, device: NewDevice, who: str) -> None:
    client = device()
    taras_id = await join(admin, client if who == "manager" else device())
    expected = 403 if who == "manager" else 401

    responses = [
        await client.get("/team/members"),
        await client.post("/team/invites", json={"email": "new@navushnyk.ua"}),
        await client.patch(f"/team/members/{taras_id}", json={"is_active": False}),
    ]

    assert [response.status_code for response in responses] == [expected] * 3
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Invite)) == 0
        assert await session.scalar(select(func.count()).select_from(UserSession)) == 2
