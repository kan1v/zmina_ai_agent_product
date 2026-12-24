import asyncio
import signal

import structlog

from app import registry  # noqa: F401  # реєструє завдання всіх модулів
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.queue import Queue, queue_app

# Скільки завдань кожної черги виконуємо одночасно.
# Відповіді здебільшого чекають на LLM, тому їх багато. Файли навантажують процесор.
CONCURRENCY = {
    Queue.REPLIES: get_settings().replies_concurrency,
    Queue.INGESTION: get_settings().ingestion_concurrency,
}
SHUTDOWN_TIMEOUT_SECONDS = 25

logger = structlog.get_logger()


async def run_workers(*, wait: bool = True) -> None:
    """Запускає по воркеру на кожну чергу в одному процесі.

    Якщо один воркер упаде, TaskGroup зупинить і другий: процес завершиться з помилкою,
    і Docker його перезапустить. Наполовину живого воркера не буває.
    """
    async with asyncio.TaskGroup() as group:
        for queue, concurrency in CONCURRENCY.items():
            group.create_task(
                queue_app.run_worker_async(
                    name=queue,
                    queues=[queue],
                    concurrency=concurrency,
                    wait=wait,
                    shutdown_graceful_timeout=SHUTDOWN_TIMEOUT_SECONDS,
                    install_signal_handlers=False,
                )
            )


async def main() -> None:
    configure_logging(json=not get_settings().is_local)

    async with queue_app.open_async():
        workers = asyncio.create_task(run_workers())
        for stop_signal in (signal.SIGINT, signal.SIGTERM):
            # Скасування не обриває завдання: воркер спершу дає їм завершитися.
            asyncio.get_running_loop().add_signal_handler(stop_signal, workers.cancel)
        try:
            await workers
        except asyncio.CancelledError:
            logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
