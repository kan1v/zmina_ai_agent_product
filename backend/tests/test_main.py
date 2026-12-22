import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app


def paths(environment: str) -> set[str]:
    app = create_app(Settings(environment=environment))
    return set(app.openapi()["paths"])


@pytest.mark.parametrize(("environment", "available"), [("local", True), ("production", False)])
def test_dev_endpoints_exist_only_locally(environment: str, available: bool) -> None:
    assert ("/dev/ping" in paths(environment)) is available


@pytest.mark.parametrize(("environment", "status"), [("local", 200), ("production", 404)])
@pytest.mark.parametrize("address", ["/docs", "/redoc", "/openapi.json"])
async def test_api_description_is_open_only_locally(
    environment: str, status: int, address: str
) -> None:
    app = create_app(Settings(environment=environment))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        assert (await client.get(address)).status_code == status
