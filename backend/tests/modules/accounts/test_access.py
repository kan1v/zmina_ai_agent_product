import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from structlog.contextvars import get_contextvars

from app.core.db import session_factory
from app.core.security import hash_password
from app.modules.accounts import repository
from app.modules.accounts.access import CurrentAdmin, CurrentUser
from app.modules.accounts.models import Role
from tests.modules.accounts.test_register import FORM

MANAGER = {"email": "taras@navushnyk.ua", "password": "диня-2026"}


@pytest.fixture
def app(app: FastAPI) -> FastAPI:
    @app.get("/dialogs")
    async def dialogs(user: CurrentUser) -> dict[str, str]:
        return {key: str(value) for key, value in get_contextvars().items()}

    @app.get("/settings")
    async def settings(admin: CurrentAdmin) -> str:
        return admin.name

    return app


async def login_as_manager(client: AsyncClient) -> None:
    tenant_id = (await client.post("/auth/register", json=FORM)).json()["tenant"]["id"]
    async with session_factory() as session:
        await repository.create_user(
            session,
            tenant_id,
            email=MANAGER["email"],
            password_hash=await hash_password(MANAGER["password"]),
            name="Тарас",
            role=Role.MANAGER,
        )
        await session.commit()
    client.cookies.clear()
    assert (await client.post("/auth/login", json=MANAGER)).status_code == 200


async def test_admin_gets_everywhere(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)

    assert (await client.get("/dialogs")).status_code == 200
    assert (await client.get("/settings")).json() == "Олена Коваль"


async def test_manager_works_with_dialogs_but_not_with_settings(client: AsyncClient) -> None:
    await login_as_manager(client)

    assert (await client.get("/dialogs")).status_code == 200
    response = await client.get("/settings")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "admin_only"


@pytest.mark.parametrize("path", ["/dialogs", "/settings"])
async def test_stranger_gets_nowhere(client: AsyncClient, path: str) -> None:
    assert (await client.get(path)).status_code == 401


async def test_each_person_sees_only_their_own_business(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    cookie_a = client.cookies["session"]
    client.cookies.clear()
    await client.post(
        "/auth/register",
        json=FORM | {"email": "ira@kvity.ua", "business_name": "Квіти", "name": "Іра"},
    )

    b = await client.get("/auth/me")
    client.cookies.clear()
    client.cookies.set("session", cookie_a)
    a = await client.get("/auth/me")

    assert (a.json()["tenant"]["name"], a.json()["name"]) == ("Навушник", "Олена Коваль")
    assert (b.json()["tenant"]["name"], b.json()["name"]) == ("Квіти", "Іра")


async def test_logs_know_whose_request_it_is(client: AsyncClient) -> None:
    user = (await client.post("/auth/register", json=FORM)).json()

    context = (await client.get("/dialogs")).json()

    assert context["tenant_id"] == user["tenant"]["id"]
    assert context["user_id"] == user["id"]
