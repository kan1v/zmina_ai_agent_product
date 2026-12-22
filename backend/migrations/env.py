from alembic import context
from sqlalchemy import create_engine

from app import registry  # noqa: F401  # завантажує моделі всіх модулів
from app.core.config import get_settings
from app.core.db import Base


def include_name(name: str | None, type_: str, parent_names: dict[str, str | None]) -> bool:
    """Таблиці черги описує сама procrastinate, autogenerate їх не чіпає."""
    return not (type_ == "table" and name is not None and name.startswith("procrastinate_"))


def run_migrations() -> None:
    engine = create_engine(get_settings().database_url)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            transaction_per_migration=True,
            include_name=include_name,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run_migrations()
