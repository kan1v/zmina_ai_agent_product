from uuid import UUID

from procrastinate import JobContext

from app.core.db import session_factory
from app.core.queue import Queue, queue_app
from app.core.retry import MAX_RETRIES, RETRY, run_or_give_up
from app.modules.catalog import service
from app.modules.catalog.models import Product


@queue_app.task(
    name="catalog.embed_products", queue=Queue.INGESTION, retry=RETRY, pass_context=True
)
async def embed_products(context: JobContext, tenant_id: str) -> None:
    failed: Product | None = None

    async def work() -> None:
        nonlocal failed
        try:
            async with session_factory() as session:
                await service.embed_products(session, UUID(tenant_id))
        except service.ProductFailedError as error:
            failed = error.product
            raise

    async def give_up() -> None:
        async with session_factory() as session:
            await service.skip_failed_product(
                session,
                UUID(tenant_id),
                failed,
                worker_died=context.job.attempts > MAX_RETRIES,
            )

    await run_or_give_up(context, work, give_up)
