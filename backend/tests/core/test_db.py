import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import engine


async def test_migrations_enable_vector_search() -> None:
    async with engine.connect() as connection:
        distance = await connection.scalar(text("SELECT '[1,0]'::vector <-> '[1,2]'::vector"))

    assert distance == 2


async def test_database_error_does_not_reveal_the_values() -> None:
    # Текст помилки потрапляє в лог, а серед значень бувають пошта й телефони.
    async with engine.connect() as connection:
        with pytest.raises(DBAPIError) as error:
            await connection.execute(
                text("SELECT 1 / 0, CAST(:email AS text)"), {"email": "olena@navushnyk.ua"}
            )

    assert "olena" not in str(error.value)
