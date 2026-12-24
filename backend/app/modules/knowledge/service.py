from uuid import UUID

from procrastinate.jobs import LockMode
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError
from app.core.queue import Queue, enqueue, fair_priority
from app.integrations.embeddings import get_embedder
from app.modules.knowledge import repository
from app.modules.knowledge.models import FaqEntry, ProcessingStatus

MAX_FAQ = get_settings().max_faq_per_tenant
FAQ_PAGE = 100


async def create_faq(
    session: AsyncSession, tenant_id: UUID, *, question: str, answer: str
) -> FaqEntry:
    # Одночасні запити можуть перевищити ліміт на кілька записів. Для захисту від зловживань
    # цього досить, а блокувати заради точності весь бізнес не варто.
    if await repository.count_faq(session, tenant_id) >= MAX_FAQ:
        raise ConflictError("faq_limit", f"Можна зберегти до {MAX_FAQ} запитань")

    entry = await repository.create_faq(session, tenant_id, question=question, answer=answer)
    await _enqueue_vector(session, entry)
    await session.commit()
    return entry


async def list_faq(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None = None
) -> list[FaqEntry]:
    return await repository.list_faq(session, tenant_id, after=after, limit=FAQ_PAGE)


async def update_faq(
    session: AsyncSession,
    tenant_id: UUID,
    faq_id: UUID,
    *,
    question: str | None,
    answer: str | None,
) -> FaqEntry:
    """Змінює текст. Запис зі станом «Помилка» обробляється знову, навіть якщо текст той самий."""
    entry = await repository.get_faq(session, tenant_id, faq_id, lock=True)
    if entry is None:
        raise _faq_not_found()

    before = (entry.question, entry.answer)
    entry.question = question or entry.question
    entry.answer = answer or entry.answer
    if (entry.question, entry.answer) != before or entry.status == ProcessingStatus.FAILED:
        # У запису зі станом «Обробляється» завдання вже є, і воно візьме новий текст.
        if entry.status != ProcessingStatus.PROCESSING:
            entry.status = ProcessingStatus.PROCESSING
            await _enqueue_vector(session, entry)
    await session.commit()
    return entry


async def delete_faq(session: AsyncSession, tenant_id: UUID, faq_id: UUID) -> None:
    if not await repository.delete_faq(session, tenant_id, faq_id):
        raise _faq_not_found()
    await session.commit()


async def embed_faq(session: AsyncSession, tenant_id: UUID, faq_id: UUID) -> None:
    """Рахує вектор запису. Викликає воркер, безпечно запускати повторно."""
    entry = await repository.get_faq(session, tenant_id, faq_id)
    # Запис видалили, або його вже порахувало інше завдання.
    if entry is None or entry.status == ProcessingStatus.READY:
        return
    question, answer = entry.question, entry.answer
    # Звільняє з'єднання з базою, поки працює модель. За цей час текст можуть змінити.
    await session.commit()

    embedder = get_embedder()
    # Разом із відповіддю: клієнт часто питає словами, які є лише в ній.
    [vector] = await embedder.embed_documents([f"{question}\n{answer}"])

    saved = await repository.save_faq_vector(
        session,
        tenant_id,
        faq_id,
        question=question,
        answer=answer,
        vector=vector,
        model=embedder.model,
    )
    if not saved and await repository.get_faq(session, tenant_id, faq_id):
        # Текст змінили, поки працювала модель. Новий рахуємо в порядку черги, а не одразу:
        # інакше хтось, хто править без упину, зайняв би воркер назавжди.
        await _enqueue_vector(session, entry)
    await session.commit()


async def mark_faq_failed(session: AsyncSession, tenant_id: UUID, faq_id: UUID) -> None:
    await repository.mark_faq_failed(session, tenant_id, faq_id)
    await session.commit()


async def _enqueue_vector(session: AsyncSession, entry: FaqEntry) -> None:
    """Кожен запис зі станом «Обробляється» має завдання. Друге зайве, але безпечне."""
    waiting = await repository.count_other_processing_faq(session, entry.tenant_id, entry.id)
    await enqueue(
        session,
        "knowledge.embed_faq",
        queue=Queue.INGESTION,
        # Один бізнес займає одне місце у воркері, решта дістається іншим.
        lock=f"ingestion:{entry.tenant_id}",
        # Завдання, яке чекає на повтор, не затримує інші завдання бізнесу.
        lock_mode=LockMode.MUTEX,
        # Одне запитання малого бізнесу не стоїть за сотнями чужих.
        priority=fair_priority(waiting),
        tenant_id=str(entry.tenant_id),
        faq_id=str(entry.id),
    )


def _faq_not_found() -> NotFoundError:
    return NotFoundError("faq_not_found", "Такого запитання немає")
