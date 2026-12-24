from uuid import UUID

from procrastinate import JobContext

from app.core.db import session_factory
from app.core.queue import Queue, queue_app
from app.core.retry import RETRY, run_or_give_up
from app.modules.knowledge import service
from app.modules.knowledge.models import DocumentFailure


@queue_app.task(name="knowledge.embed_faq", queue=Queue.INGESTION, retry=RETRY, pass_context=True)
async def embed_faq(context: JobContext, tenant_id: str, faq_id: str) -> None:
    async def work() -> None:
        async with session_factory() as session:
            await service.embed_faq(session, UUID(tenant_id), UUID(faq_id))

    async def give_up() -> None:
        async with session_factory() as session:
            await service.mark_faq_failed(session, UUID(tenant_id), UUID(faq_id))

    await run_or_give_up(context, work, give_up)


@queue_app.task(
    name="knowledge.process_document", queue=Queue.INGESTION, retry=RETRY, pass_context=True
)
async def process_document(context: JobContext, tenant_id: str, document_id: str) -> None:
    async def work() -> None:
        async with session_factory() as session:
            await service.process_document(session, UUID(tenant_id), UUID(document_id))

    async def give_up() -> None:
        async with session_factory() as session:
            await service.mark_document_failed(
                session, UUID(tenant_id), UUID(document_id), DocumentFailure.INTERNAL
            )

    await run_or_give_up(context, work, give_up)
