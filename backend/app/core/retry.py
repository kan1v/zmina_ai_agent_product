"""Що робити, коли завдання воркера не вдалося."""

import asyncio
from collections.abc import Awaitable, Callable

import structlog
from procrastinate import JobContext
from procrastinate.jobs import Job
from procrastinate.retry import BaseRetryStrategy, RetryDecision

from app.core.config import get_settings

MAX_RETRIES = get_settings().job_retries
LONGEST_WAIT_SECONDS = 600

logger = structlog.get_logger()


class GiveUpFailedError(Exception):
    """Не вдалося навіть записати відмову, наприклад зникла база."""


class Retry(BaseRetryStrategy):
    """Повторює завдання через 5 с, 25 с, 2 хв, далі що 10 хв, а потім здається."""

    def get_retry_decision(self, *, exception: BaseException, job: Job) -> RetryDecision | None:
        # Сервер перезапускають: завдання не винне, одразу повертаємо його в чергу.
        # Спробу procrastinate все одно рахує, тож безкінечно повторюватися воно не буде.
        if isinstance(exception, asyncio.CancelledError):
            return RetryDecision(retry_in={"seconds": 0})
        # Відмову треба записати обов'язково, тому тут повторюємо й понад ліміт.
        if job.attempts >= MAX_RETRIES and not isinstance(exception, GiveUpFailedError):
            return None
        return RetryDecision(
            retry_in={"seconds": min(5 ** (job.attempts + 1), LONGEST_WAIT_SECONDS)}
        )


RETRY = Retry()


async def run_or_give_up(
    context: JobContext,
    work: Callable[[], Awaitable[None]],
    give_up: Callable[[], Awaitable[None]],
) -> None:
    """Виконує work. Коли повторів більше не буде, викликає give_up.

    У give_up записуємо стан «Помилка», інакше людина вічно бачила б «Обробляється».
    """
    # Стільки спроб без жодної помилки буває, коли завдання щоразу вбиває сам воркер.
    if context.job.attempts > MAX_RETRIES:
        logger.error("job_given_up", job_id=context.job.id, task=context.job.task_name)
        await _give_up(give_up)
        return
    try:
        await work()
    except Exception as error:
        if RETRY.get_retry_decision(exception=error, job=context.job) is None:
            await _give_up(give_up)
        raise


async def _give_up(give_up: Callable[[], Awaitable[None]]) -> None:
    try:
        await give_up()
    except Exception as error:
        raise GiveUpFailedError from error
