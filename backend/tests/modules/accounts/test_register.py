import asyncio
from typing import Any
from uuid import UUID

import pytest
from argon2 import PasswordHasher
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.db import session_factory
from app.modules.accounts import repository
from app.modules.accounts.models import Role, Tenant, User

FORM = {
    "business_name": "Навушник",
    "name": "Олена Коваль",
    "email": "olena@navushnyk.ua",
    "password": "кавун-2026",
}


async def count_tenants() -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(Tenant)) or 0


async def test_registration_creates_a_business_with_its_admin(client: AsyncClient) -> None:
    response = await client.post("/auth/register", json=FORM)

    assert response.status_code == 201
    async with session_factory() as session:
        tenant = (await session.scalars(select(Tenant))).one()
        user = (await session.scalars(select(User))).one()
    assert response.json() == {
        "id": str(user.id),
        "name": "Олена Коваль",
        "email": "olena@navushnyk.ua",
        "role": "admin",
        "tenant": {"id": str(tenant.id), "name": "Навушник"},
    }
    assert (user.tenant_id, user.role, user.is_active) == (tenant.id, Role.ADMIN, True)


async def test_password_is_stored_only_as_a_hash(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)

    async with session_factory() as session:
        password_hash = (await session.scalars(select(User.password_hash))).one()
    assert "кавун" not in password_hash
    assert PasswordHasher().verify(password_hash, "кавун-2026")


async def test_each_business_gets_its_own_admin(client: AsyncClient) -> None:
    first = await client.post("/auth/register", json=FORM)
    second = await client.post("/auth/register", json=FORM | {"email": "taras@kvity.ua"})

    assert first.json()["tenant"]["id"] != second.json()["tenant"]["id"]


@pytest.mark.parametrize("email", ["olena@navushnyk.ua", " Olena@NAVUSHNYK.ua "])
async def test_taken_email_is_refused_and_leaves_no_empty_business(
    client: AsyncClient, email: str
) -> None:
    await client.post("/auth/register", json=FORM)

    response = await client.post("/auth/register", json=FORM | {"email": email})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"
    assert await count_tenants() == 1


async def test_two_simultaneous_registrations_create_one_account(client: AsyncClient) -> None:
    responses = await asyncio.gather(*[client.post("/auth/register", json=FORM) for _ in range(5)])

    assert sorted(response.status_code for response in responses) == [201, 409, 409, 409, 409]
    assert await count_tenants() == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("business_name", "   "),
        ("business_name", "а" * 121),
        ("business_name", "Навуш\x00ник"),
        ("business_name", "Навушник\u202eамрис"),  # перевертає текст на екрані
        ("name", ""),
        ("name", "Олена\nКоваль"),
        ("email", "olena"),
        ("email", "olena@navushnyk.ua\x00"),
        ("password", "кавун-7"),
        ("password", "п" * 129),
        ("password", None),
    ],
)
async def test_bad_field_is_named_and_nothing_is_saved(
    client: AsyncClient, field: str, value: Any
) -> None:
    response = await client.post("/auth/register", json=FORM | {field: value})

    assert response.status_code == 422
    assert [item["field"] for item in response.json()["error"]["fields"]] == [field]
    assert await count_tenants() == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("business_name", "а" * 120),
        ("name", "О"),
        ("name", "Мар'яна Д’Артаньян-Їжак 👩‍💻"),
        ("password", "кавун-78"),
        ("password", "п" * 128),
    ],
)
async def test_values_on_the_edge_are_accepted(client: AsyncClient, field: str, value: str) -> None:
    response = await client.post("/auth/register", json=FORM | {field: value})

    assert response.status_code == 201


async def test_database_refuses_email_with_capital_letters() -> None:
    # Інакше код, який забув про малі літери, створив би другий акаунт тієї самої людини.
    async with session_factory() as session:
        tenant = await repository.create_tenant(session, name="Навушник")
        with pytest.raises(IntegrityError, match="ck_users_email_lowercase"):
            await repository.create_user(
                session,
                tenant.id,
                email="Olena@navushnyk.ua",
                password_hash="-",
                name="Олена",
                role=Role.ADMIN,
            )


async def test_rejected_password_is_not_sent_back(client: AsyncClient) -> None:
    response = await client.post("/auth/register", json=FORM | {"password": "кавун-7"})

    assert "кавун" not in response.text


async def test_user_cannot_register_into_a_foreign_business(client: AsyncClient) -> None:
    stranger = (await client.post("/auth/register", json=FORM)).json()["tenant"]["id"]

    response = await client.post(
        "/auth/register", json=FORM | {"email": "taras@kvity.ua", "tenant_id": stranger}
    )

    assert response.json()["tenant"]["id"] != stranger
    async with session_factory() as session:
        members = await session.scalars(select(User.email).where(User.tenant_id == UUID(stranger)))
        assert members.all() == ["olena@navushnyk.ua"]
