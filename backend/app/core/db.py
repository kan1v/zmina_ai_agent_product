from collections.abc import AsyncIterator
from enum import StrEnum

from sqlalchemy import Enum, MetaData
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings

engine = create_async_engine(
    get_settings().database_url,
    # Перед використанням перевіряє, чи з'єднання ще живе.
    pool_pre_ping=True,
    # Текст помилки потрапляє в лог, тому значень запиту в ньому бути не повинно.
    hide_parameters=True,
    connect_args={"connect_timeout": 5},
)
session_factory = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    # Передбачувані імена обмежень потрібні, щоб міграції могли їх змінювати.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


def one_of(values: type[StrEnum], name: str) -> Enum:
    """Колонка, у якій база дозволяє лише ці значення."""
    return Enum(
        values,
        name=name,
        native_enum=False,
        create_constraint=True,
        values_callable=lambda members: [member.value for member in members],
    )


def get_engine() -> AsyncEngine:
    return engine


async def get_session() -> AsyncIterator[AsyncSession]:
    """Одна сесія на запит. Зберігає зміни той, хто викликав commit()."""
    async with session_factory() as session:
        yield session
