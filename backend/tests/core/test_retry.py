import asyncio
from datetime import UTC, datetime

import pytest
from procrastinate.jobs import Job
from procrastinate.retry import RetryDecision

from app.core import retry
from app.core.queue import Queue
from app.core.retry import MAX_RETRIES, RETRY


def decision(error: BaseException, attempts: int) -> RetryDecision | None:
    job = Job(
        id=1,
        queue=Queue.INGESTION,
        lock=None,
        queueing_lock=None,
        task_name="tests.any",
        attempts=attempts,
    )
    return RETRY.get_retry_decision(exception=error, job=job)


def test_failed_job_is_repeated_a_limited_number_of_times() -> None:
    allowed = [decision(RuntimeError(), attempts) is not None for attempts in range(6)]

    assert allowed == [True, True, True, True, False, False]


def test_pause_grows_up_to_ten_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retry, "MAX_RETRIES", 100)
    now = datetime.now(UTC)
    pauses = []
    for attempts in (0, 1, 2, 3, 50):
        decided = decision(RuntimeError(), attempts)
        assert decided is not None and decided.retry_at is not None
        pauses.append(round((decided.retry_at - now).total_seconds()))

    assert pauses == [5, 25, 125, 600, 600]


@pytest.mark.parametrize("attempts", [0, MAX_RETRIES])
def test_job_cut_off_by_a_restart_always_returns_to_the_queue(attempts: int) -> None:
    assert decision(asyncio.CancelledError(), attempts) is not None
