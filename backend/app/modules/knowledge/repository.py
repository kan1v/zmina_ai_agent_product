from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.knowledge.models import FaqEntry, ProcessingStatus


async def count_faq(session: AsyncSession, tenant_id: UUID) -> int:
    query = select(func.count()).select_from(FaqEntry).where(FaqEntry.tenant_id == tenant_id)
    return await session.scalar(query) or 0


async def count_other_processing_faq(session: AsyncSession, tenant_id: UUID, faq_id: UUID) -> int:
    """Скільки інших записів бізнесу ще чекає на вектор."""
    query = (
        select(func.count())
        .select_from(FaqEntry)
        .where(
            FaqEntry.tenant_id == tenant_id,
            FaqEntry.id != faq_id,
            FaqEntry.status == ProcessingStatus.PROCESSING,
        )
    )
    return await session.scalar(query) or 0


async def create_faq(
    session: AsyncSession, tenant_id: UUID, *, question: str, answer: str
) -> FaqEntry:
    entry = FaqEntry(tenant_id=tenant_id, question=question, answer=answer)
    session.add(entry)
    await session.flush()
    return entry


async def list_faq(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None, limit: int
) -> list[FaqEntry]:
    """У порядку додавання: UUID v7 зростають із часом."""
    query = (
        select(FaqEntry).where(FaqEntry.tenant_id == tenant_id).order_by(FaqEntry.id).limit(limit)
    )
    if after is not None:
        query = query.where(FaqEntry.id > after)
    return list(await session.scalars(query))


async def get_faq(
    session: AsyncSession, tenant_id: UUID, faq_id: UUID, *, lock: bool = False
) -> FaqEntry | None:
    """З lock ніхто інший не змінить запис до commit()."""
    query = select(FaqEntry).where(FaqEntry.tenant_id == tenant_id, FaqEntry.id == faq_id)
    return await session.scalar(query.with_for_update() if lock else query)


async def delete_faq(session: AsyncSession, tenant_id: UUID, faq_id: UUID) -> bool:
    """False, якщо в цьому бізнесі такого запису немає."""
    deleted = await session.scalar(
        delete(FaqEntry)
        .where(FaqEntry.tenant_id == tenant_id, FaqEntry.id == faq_id)
        .returning(FaqEntry.id)
    )
    return deleted is not None


async def save_faq_vector(
    session: AsyncSession,
    tenant_id: UUID,
    faq_id: UUID,
    *,
    question: str,
    answer: str,
    vector: list[float],
    model: str,
) -> bool:
    """Зберігає вектор саме цього тексту. False, якщо текст уже інший або запис видалили."""
    saved = await session.scalar(
        update(FaqEntry)
        .where(
            FaqEntry.tenant_id == tenant_id,
            FaqEntry.id == faq_id,
            FaqEntry.question == question,
            FaqEntry.answer == answer,
        )
        .values(embedding=vector, embedding_model=model, status=ProcessingStatus.READY)
        .returning(FaqEntry.id)
    )
    return saved is not None


async def mark_faq_failed(session: AsyncSession, tenant_id: UUID, faq_id: UUID) -> None:
    await session.execute(
        update(FaqEntry)
        .where(
            FaqEntry.tenant_id == tenant_id,
            FaqEntry.id == faq_id,
            FaqEntry.status == ProcessingStatus.PROCESSING,
        )
        .values(status=ProcessingStatus.FAILED)
    )
