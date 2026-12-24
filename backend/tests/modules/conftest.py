import pytest_asyncio
from sqlalchemy import text

from app.core.db import Base, engine


@pytest_asyncio.fixture(autouse=True)
async def empty_tables() -> None:
    """Кожен тест модуля починає з порожніх таблиць."""
    names = ", ".join(table.name for table in Base.metadata.sorted_tables)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {names} CASCADE"))
