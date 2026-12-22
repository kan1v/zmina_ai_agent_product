from sqlalchemy import text

from app.core.db import engine


async def test_migrations_enable_vector_search() -> None:
    async with engine.connect() as connection:
        distance = await connection.scalar(text("SELECT '[1,0]'::vector <-> '[1,2]'::vector"))

    assert distance == 2
