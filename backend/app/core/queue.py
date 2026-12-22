from enum import StrEnum
from typing import Any

from procrastinate import App, PsycopgConnector
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings


class Queue(StrEnum):
    # Відповіді клієнтам. Не повинні чекати, поки обробляється великий каталог.
    REPLIES = "replies"
    # Усе довге: файли, каталог, сайт, перевірка якості.
    INGESTION = "ingestion"


queue_app = App(
    connector=PsycopgConnector(conninfo=get_settings().conninfo_for(get_settings().postgres_db))
)


async def enqueue(
    session: AsyncSession,
    task_name: str,
    *,
    queue: Queue,
    lock: str | None = None,
    **task_kwargs: Any,
) -> int:
    """Ставить завдання в чергу в тій самій транзакції, що й решта змін сесії.

    Завдання з'явиться лише після commit(). Так не буває, що повідомлення збережено,
    а завдання загубилося, або навпаки. Завдання з однаковим lock виконуються по черзі.

    Завдання вказуємо за назвою, а не імпортуємо. Інакше вийде коло: service ставить
    завдання, а завдання викликає service. Невідома назва одразу дає помилку.

    Передавайте лише ідентифікатори: procrastinate пише аргументи в лог і зберігає в базі.
    """
    connection = await session.connection()
    raw_connection = await connection.get_raw_connection()
    deferrer = queue_app.configure_task(
        task_name,
        allow_unknown=False,
        queue=queue,
        lock=lock,
        connection=raw_connection.driver_connection,
    )
    return await deferrer.defer_async(**task_kwargs)
