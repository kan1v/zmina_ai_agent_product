from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.core.db import session_factory
from app.core.queue import queue_app
from app.core.rate_limit import RateLimit
from app.modules.accounts.models import Invite, UserSession
from app.modules.accounts.tasks import delete_expired
from tests.modules.accounts.test_register import FORM

MODELS = (UserSession, RateLimit, Invite)


async def count(model: type[UserSession] | type[RateLimit] | type[Invite]) -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_daily_task_deletes_only_what_has_expired(client: AsyncClient) -> None:
    await client.post("/auth/register", json=FORM)
    await client.post("/team/invites", json={"email": "taras@navushnyk.ua"})
    await delete_expired(0)
    assert [await count(model) for model in MODELS] == [1, 1, 1]

    async with session_factory() as session:
        for model in MODELS:
            await session.execute(
                update(model).values(expires_at=func.now() - timedelta(seconds=1))
            )
        await session.commit()
    await delete_expired(0)
    assert [await count(model) for model in MODELS] == [0, 0, 0]


def test_task_is_on_the_schedule() -> None:
    scheduled = {
        task.task.name: task.cron for task in queue_app.periodic_registry.periodic_tasks.values()
    }

    assert scheduled["accounts.delete_expired"] == "0 3 * * *"
