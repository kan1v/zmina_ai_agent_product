import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.db import engine
from app.core.queue import queue_app
from app.integrations.embeddings import EMBEDDING_SIZE
from app.modules.knowledge import service
from app.worker import run_workers
from tests.conftest import Jobs
from tests.modules.accounts.test_register import FORM

type RunJobs = Callable[[], Awaitable[None]]


class FakeEmbedder:
    """Рахує «вектор» миттєво й запам'ятовує тексти. Може зламатися на потрібному слові."""

    model = "test-model"

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.broken_word: str | None = None
        self.while_computing: Callable[[], Awaitable[object]] | None = None

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [await self.embed_query(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        self.texts.append(text)
        if self.while_computing:
            action, self.while_computing = self.while_computing, None
            await action()
        if self.broken_word and self.broken_word in text:
            raise RuntimeError("модель зламалася")
        return [float(len(text))] + [0.0] * (EMBEDDING_SIZE - 1)


@pytest.fixture(autouse=True)
def embedder(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    fake = FakeEmbedder()
    monkeypatch.setattr(service, "get_embedder", lambda: fake)
    return fake


@pytest.fixture
def run_jobs(jobs: Jobs) -> RunJobs:
    """Запускає справжній воркер, поки в черзі є робота, яку вже час виконувати."""

    async def has_work() -> bool:
        async with engine.connect() as connection:
            query = (
                "SELECT count(*) FROM procrastinate_jobs"
                " WHERE status = 'todo' AND (scheduled_at IS NULL OR scheduled_at <= now())"
            )
            return bool(await connection.scalar(text(query)))

    async def run() -> None:
        # З wait=False воркер зупиняється, щойно вільних завдань немає. Завдання, яке чекало
        # на інше завдання того самого бізнесу, забирає наступний запуск.
        async with queue_app.open_async(), asyncio.timeout(10):
            while await has_work():
                await run_workers(wait=False)

    return run


@pytest_asyncio.fixture
async def admin(client: AsyncClient) -> AsyncClient:
    await client.post("/auth/register", json=FORM)
    return client


@pytest_asyncio.fixture
async def other_admin(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """Адмін іншого бізнесу."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/auth/register", json=FORM | {"email": "ivan@kvity.ua"})
        yield client
