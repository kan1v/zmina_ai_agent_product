import asyncio

import pytest
from procrastinate.exceptions import TaskNotFound

from app.core.db import session_factory
from app.core.queue import Queue, enqueue, queue_app
from app.worker import run_workers
from tests.conftest import Jobs


async def test_job_is_saved_together_with_the_transaction(jobs: Jobs) -> None:
    async with session_factory() as session:
        await enqueue(session, "system.ping", queue=Queue.REPLIES)
        assert await jobs() == []  # транзакцію ще не завершено, інші її не бачать

        await session.commit()

    assert await jobs() == [("replies", "todo")]


async def test_job_disappears_when_the_transaction_is_rolled_back(jobs: Jobs) -> None:
    async with session_factory() as session:
        await enqueue(session, "system.ping", queue=Queue.REPLIES)
        await session.rollback()

    assert await jobs() == []


async def test_typo_in_task_name_fails_immediately(jobs: Jobs) -> None:
    async with session_factory() as session:
        with pytest.raises(TaskNotFound):
            await enqueue(session, "system.pnig", queue=Queue.REPLIES)


async def test_worker_process_serves_both_queues(jobs: Jobs) -> None:
    async with session_factory() as session:
        await enqueue(session, "system.ping", queue=Queue.REPLIES)
        await enqueue(session, "system.ping", queue=Queue.INGESTION)
        await session.commit()

    async with queue_app.open_async():
        await run_workers(wait=False)

    assert await jobs() == [("replies", "succeeded"), ("ingestion", "succeeded")]


async def test_started_job_finishes_when_the_worker_is_stopped(jobs: Jobs) -> None:
    started, finish = asyncio.Event(), asyncio.Event()

    @queue_app.task(name="tests.slow")
    async def slow() -> None:
        started.set()
        await finish.wait()

    async with session_factory() as session:
        await enqueue(session, "tests.slow", queue=Queue.REPLIES)
        await session.commit()

    async with queue_app.open_async():
        workers = asyncio.create_task(run_workers())
        async with asyncio.timeout(5):
            await started.wait()
            workers.cancel()
            await asyncio.sleep(0)
            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await workers

    assert await jobs() == [("replies", "succeeded")]
