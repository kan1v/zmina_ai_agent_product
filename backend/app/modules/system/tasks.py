import structlog
from procrastinate.exceptions import ConnectorException

from app.core.config import get_settings
from app.core.queue import Queue, queue_app

FINISHED_JOBS_HOURS = get_settings().finished_jobs_days * 24

logger = structlog.get_logger()


@queue_app.task(name="system.ping")
async def ping() -> None:
    """Пробне завдання: показує, що черга й воркер працюють."""
    logger.info("ping")


# У черзі replies, бо ingestion саме в цей час може бути зайнята довгою роботою.
@queue_app.periodic(cron="* * * * *")
@queue_app.task(name="system.retry_stalled", queue=Queue.REPLIES)
async def retry_stalled(timestamp: int) -> None:
    """Повертає в чергу завдання воркерів, які раптово зникли.

    Воркер щодесять секунд відмічається в базі. Якщо відмітки немає 30 секунд, його немає.
    """
    for job in await queue_app.job_manager.get_stalled_jobs():
        try:
            await queue_app.job_manager.retry_job(job)
        except ConnectorException:
            # Завдання щойно завершилося саме. Решту однаково треба повернути.
            logger.warning("stalled_job_not_returned", job_id=job.id, task=job.task_name)
        else:
            logger.warning("stalled_job_returned", job_id=job.id, task=job.task_name)


@queue_app.periodic(cron="30 3 * * *")
@queue_app.task(name="system.delete_old_jobs", queue=Queue.INGESTION)
async def delete_old_jobs(timestamp: int) -> None:
    """Завершені завдання зберігаємо, щоб розібратися в помилках, а потім видаляємо."""
    await queue_app.job_manager.delete_old_jobs(
        nb_hours=FINISHED_JOBS_HOURS,
        include_failed=True,
        include_cancelled=True,
        include_aborted=True,
    )
