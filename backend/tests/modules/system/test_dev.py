from httpx import AsyncClient

from tests.conftest import Jobs


async def test_ping_endpoint_enqueues_a_job(client: AsyncClient, jobs: Jobs) -> None:
    response = await client.post("/dev/ping", json={"queue": "ingestion"})

    assert response.status_code == 202
    assert await jobs() == [("ingestion", "todo")]
