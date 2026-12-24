from app.core.db import session_factory
from app.core.queue import Queue, queue_app
from app.modules.accounts import service


@queue_app.periodic(cron="0 3 * * *")
@queue_app.task(name="accounts.delete_expired", queue=Queue.INGESTION)
async def delete_expired(timestamp: int) -> None:
    """Щоночі прибирає прострочені сесії та лічильники. Вони вже не діють, лише займають місце."""
    async with session_factory() as session:
        await service.delete_expired(session)
