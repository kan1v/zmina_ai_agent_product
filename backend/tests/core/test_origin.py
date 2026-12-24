import pytest
from fastapi import FastAPI
from httpx import AsyncClient


@pytest.fixture
def app(app: FastAPI) -> FastAPI:
    @app.api_route("/thing", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def thing() -> str:
        return "зроблено"

    return app


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "origin", ["https://evil.example", "http://test.evil.example", "http://test:8000", "null", ""]
)
async def test_foreign_site_cannot_change_anything(
    client: AsyncClient, method: str, origin: str
) -> None:
    response = await client.request(method, "/thing", headers={"Origin": origin})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "foreign_origin"
    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize("headers", [{"Origin": "http://test"}, {"Origin": "https://TEST"}, {}])
async def test_our_site_and_programs_without_origin_are_allowed(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.post("/thing", headers=headers)

    assert response.status_code == 200


async def test_reading_is_allowed_from_anywhere(client: AsyncClient) -> None:
    response = await client.get("/thing", headers={"Origin": "https://evil.example"})

    assert response.status_code == 200
