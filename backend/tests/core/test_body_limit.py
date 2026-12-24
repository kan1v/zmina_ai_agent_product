from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.core.body_limit import MAX_BODY_BYTES

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def app(app: FastAPI) -> FastAPI:
    @app.post("/json")
    async def json(body: dict[str, str]) -> int:
        return len(body["text"])

    return app


def json_of(size: int) -> bytes:
    return b'{"text":"' + b"a" * (size - 11) + b'"}'


async def test_body_up_to_the_limit_is_accepted(client: AsyncClient) -> None:
    response = await client.post("/json", content=json_of(MAX_BODY_BYTES), headers=JSON)

    assert response.status_code == 200
    assert response.json() == MAX_BODY_BYTES - 11


async def test_bigger_body_is_refused(client: AsyncClient) -> None:
    response = await client.post("/json", content=json_of(MAX_BODY_BYTES + 1), headers=JSON)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "body_too_large"


async def test_endless_body_without_length_is_not_read_to_the_end(client: AsyncClient) -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        while sent < 50 * MAX_BODY_BYTES:
            sent += 65536
            yield b"a" * 65536

    response = await client.post("/json", content=endless(), headers=JSON)

    assert response.status_code == 413
    assert sent <= MAX_BODY_BYTES + 65536
