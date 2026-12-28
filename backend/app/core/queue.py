from enum import StrEnum
from time import time
from typing import Any
from uuid import UUID

from procrastinate import App, PsycopgConnector
from procrastinate.jobs import LockMode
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


# Приблизно стільки секунд рахується вектор довгого тексту.
SECONDS_PER_JOB = 5
# Відлік від 2026 року: пріоритет у базі — звичайне ціле число, повний час туди не вміститься.
START = 1_767_225_600


def fair_priority(waiting: int) -> int:
    """Пріоритет завдання бізнесу, у якого вже чекає waiting інших.

    Кожне з них відсуває нове на кілька секунд, тому великий бізнес не затримує малий.
    Час теж враховано: старіше завдання зрештою випереджає всі нові й не чекає вічно.
    """
    return START - int(time()) - waiting * SECONDS_PER_JOB


async def enqueue(
    session: AsyncSession,
    task_name: str,
    *,
    queue: Queue,
    lock: str | None = None,
    lock_mode: LockMode = LockMode.ORDERED,
    priority: int = 0,
    **task_kwargs: Any,
) -> int:
    """Ставить завдання в чергу в тій самій транзакції, що й решта змін сесії.

    Завдання з'явиться лише після commit(). Так не буває, що повідомлення збережено,
    а завдання загубилося, або навпаки.

    Завдання з однаковим lock не виконуються одночасно. З ORDERED вони ще й ідуть строго
    по порядку: якщо перше чекає на повтор, чекають і наступні. З MUTEX наступні не чекають.
    Завдання з більшим priority виконуються раніше.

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
        lock_mode=lock_mode,
        priority=priority,
        connection=raw_connection.driver_connection,
    )
    return await deferrer.defer_async(**task_kwargs)


async def enqueue_ingestion(
    session: AsyncSession, task_name: str, tenant_id: UUID, *, waiting: int, **ids: str
) -> None:
    """Ставить довге завдання бізнесу так, щоб великий бізнес не затримував малий.

    waiting — скільки інших завдань цього бізнесу вже чекає.
    """
    await enqueue(
        session,
        task_name,
        queue=Queue.INGESTION,
        # Один бізнес займає одне місце у воркері, решта дістається іншим.
        lock=f"ingestion:{tenant_id}",
        # Завдання, яке чекає на повтор, не затримує інші завдання бізнесу.
        lock_mode=LockMode.MUTEX,
        # Одне запитання малого бізнесу не стоїть за сотнями чужих.
        priority=fair_priority(waiting),
        tenant_id=str(tenant_id),
        **ids,
    )
