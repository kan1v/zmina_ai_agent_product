import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

# Тести працюють лише з окремою базою. Задаємо її до імпорту застосунку.
TEST_DB = "zmina_test"
os.environ["POSTGRES_DB"] = TEST_DB
os.environ["ENVIRONMENT"] = "local"
# Тести рахують спроби, тому не мають залежати від чисел у вашому .env.
os.environ["LOGIN_ATTEMPTS_PER_EMAIL"] = "10"
os.environ["LOGIN_ATTEMPTS_PER_IP"] = "50"
os.environ["REGISTER_ATTEMPTS_PER_IP"] = "10"
os.environ["ACCEPT_INVITE_ATTEMPTS_PER_IP"] = "20"
os.environ["SESSION_DAYS"] = "14"
os.environ["INVITE_DAYS"] = "3"
os.environ["MAX_HASHES"] = "40"
os.environ["MAX_FAQ_PER_TENANT"] = "500"
os.environ["MAX_DOCUMENTS_PER_TENANT"] = "100"
os.environ["MAX_FILE_MB"] = "10"
os.environ["MAX_PRODUCTS_PER_TENANT"] = "5000"
os.environ["MAX_PRICE_LISTS"] = "10"
os.environ["MAX_DOCUMENT_CHARS"] = "500000"
os.environ["SITES_PER_HOUR"] = "20"
os.environ["MAX_SITE_PAGES"] = "50"
os.environ["MAX_PAGE_MB"] = "2"
os.environ["PAGE_SECONDS"] = "15"
os.environ["EXTRACTION_SECONDS"] = "60"
os.environ["EXTRACTION_MEMORY_MB"] = "512"
os.environ["JOB_RETRIES"] = "4"
os.environ["FINISHED_JOBS_DAYS"] = "7"

import psycopg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from psycopg import sql
from sqlalchemy import text

from app.core.config import BACKEND_DIR, get_settings
from app.core.db import engine
from app.core.queue import queue_app
from app.integrations import safe_http
from app.main import create_app
from tests.integrations.internet import Internet

# Повертає всі завдання: (черга, стан).
type Jobs = Callable[[], Awaitable[list[tuple[str, str]]]]


@pytest.fixture(scope="session", autouse=True)
def database() -> Iterator[None]:
    """Створює чисту тестову базу й застосовує всі міграції."""
    admin_conninfo = get_settings().conninfo_for("postgres")
    with psycopg.connect(admin_conninfo, autocommit=True) as connection:
        name = sql.Identifier(TEST_DB)
        connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        connection.execute(sql.SQL("CREATE DATABASE {}").format(name))
    command.upgrade(Config(BACKEND_DIR / "alembic.ini"), "heads")
    yield


@pytest_asyncio.fixture(scope="session", autouse=True)
async def close_engine() -> AsyncIterator[None]:
    yield
    await engine.dispose()


@pytest.fixture
def app() -> FastAPI:
    return create_app()


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture
async def jobs(monkeypatch: pytest.MonkeyPatch) -> Jobs:
    """Очищає чергу перед тестом і дає функцію, яка показує її вміст."""
    # Завдання за розкладом не з'являються самі: інакше результат залежав би від годинника.
    monkeypatch.setattr(queue_app, "periodic_defaults", {"max_delay": 0})
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE procrastinate_jobs CASCADE"))

    async def read_jobs() -> list[tuple[str, str]]:
        async with engine.connect() as connection:
            rows = await connection.execute(
                text("SELECT queue_name, status::text FROM procrastinate_jobs ORDER BY id")
            )
            return [(row.queue_name, row.status) for row in rows]

    return read_jobs


@pytest_asyncio.fixture
async def internet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Internet]:
    """Сайти для тесту. Перевірка адрес справжня, підмінено лише DNS і саме з'єднання."""
    fake = Internet()
    server = await fake.start()
    monkeypatch.setattr(safe_http, "resolve", fake.resolve)
    monkeypatch.setattr(safe_http, "NETWORK", fake)
    yield fake
    server.close()
