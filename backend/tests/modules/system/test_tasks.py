from collections.abc import Iterable

import pytest
from procrastinate.jobs import Job
from sqlalchemy import text

from app.core.db import engine, session_factory
from app.core.queue import Queue, enqueue, queue_app
from app.modules.system.tasks import delete_old_jobs, retry_stalled
from app.worker import run_workers
from tests.conftest import Jobs


async def add_job(change: str) -> None:
    async with session_factory() as session:
        job_id = await enqueue(session, "system.ping", queue=Queue.REPLIES)
        await session.commit()
    async with engine.begin() as connection:
        await connection.execute(
            text(f"UPDATE procrastinate_jobs SET {change} WHERE id = :id"),  # noqa: S608
            {"id": job_id},
        )


async def test_only_jobs_of_dead_workers_return_to_the_queue(jobs: Jobs) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_workers"))
        alive, dead = await connection.scalars(
            text(
                "INSERT INTO procrastinate_workers (last_heartbeat)"
                " VALUES (now()), (now() - interval '1 minute') RETURNING id"
            )
        )
    await add_job(f"status = 'doing', worker_id = {alive}")
    await add_job(f"status = 'doing', worker_id = {dead}")
    await add_job("status = 'doing', worker_id = NULL")

    async with queue_app.open_async():
        await retry_stalled(0)

    assert await jobs() == [("replies", "doing"), ("replies", "todo"), ("replies", "todo")]


async def test_job_that_finished_meanwhile_does_not_stop_the_others(
    jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_job("status = 'doing', worker_id = NULL")
    await add_job("status = 'doing', worker_id = NULL")
    get_stalled_jobs = queue_app.job_manager.get_stalled_jobs

    async def first_one_finishes() -> Iterable[Job]:
        stalled = await get_stalled_jobs()
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE procrastinate_jobs SET status = 'succeeded'"
                    " WHERE id = (SELECT min(id) FROM procrastinate_jobs)"
                )
            )
        return stalled

    async with queue_app.open_async():
        monkeypatch.setattr(queue_app.job_manager, "get_stalled_jobs", first_one_finishes)
        await retry_stalled(0)

    assert await jobs() == [("replies", "succeeded"), ("replies", "todo")]


async def test_finished_jobs_are_kept_for_a_week(jobs: Jobs) -> None:
    await add_job("priority = 0")
    async with queue_app.open_async():
        await run_workers(wait=False)
        await delete_old_jobs(0)
        assert ("replies", "succeeded") in await jobs()

        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE procrastinate_events SET at = at - interval '8 days'")
            )
        await add_job("priority = 0")
        await delete_old_jobs(0)

    assert await jobs() == [("replies", "todo")]


def test_tasks_are_on_the_schedule() -> None:
    scheduled = {
        task.task.name: task.cron for task in queue_app.periodic_registry.periodic_tasks.values()
    }

    assert scheduled["system.retry_stalled"] == "* * * * *"
    assert scheduled["system.delete_old_jobs"] == "30 3 * * *"
