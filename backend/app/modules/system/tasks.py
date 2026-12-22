import structlog

from app.core.queue import queue_app

logger = structlog.get_logger()


@queue_app.task(name="system.ping")
async def ping() -> None:
    """Пробне завдання: показує, що черга й воркер працюють."""
    logger.info("ping")
