from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.processing import ProcessingStatus
from app.modules.knowledge.models import (
    Chunk,
    Document,
    DocumentFailure,
    FaqEntry,
)


async def count_faq(session: AsyncSession, tenant_id: UUID) -> int:
    query = select(func.count()).select_from(FaqEntry).where(FaqEntry.tenant_id == tenant_id)
    return await session.scalar(query) or 0


async def count_other_processing(session: AsyncSession, tenant_id: UUID, item_id: UUID) -> int:
    """Скільки інших записів і файлів бізнесу ще обробляється."""
    total = 0
    for table in (FaqEntry, Document):
        query = (
            select(func.count())
            .select_from(table)
            .where(
                table.tenant_id == tenant_id,
                table.id != item_id,
                table.status == ProcessingStatus.PROCESSING,
            )
        )
        total += await session.scalar(query) or 0
    return total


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


async def count_documents(session: AsyncSession, tenant_id: UUID) -> int:
    query = select(func.count()).select_from(Document).where(Document.tenant_id == tenant_id)
    return await session.scalar(query) or 0


async def create_document(
    session: AsyncSession, tenant_id: UUID, *, name: str, content: bytes, content_hash: str
) -> Document | None:
    """None, якщо такий файл у бізнесу вже є."""
    return await session.scalar(
        postgres_insert(Document)
        .values(
            tenant_id=tenant_id,
            name=name,
            size=len(content),
            content=content,
            content_hash=content_hash,
        )
        .on_conflict_do_nothing(index_elements=[Document.tenant_id, Document.content_hash])
        .returning(Document)
    )


async def list_documents(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None, limit: int
) -> list[Document]:
    query = (
        select(Document).where(Document.tenant_id == tenant_id).order_by(Document.id).limit(limit)
    )
    if after is not None:
        query = query.where(Document.id > after)
    return list(await session.scalars(query))


async def get_document(
    session: AsyncSession, tenant_id: UUID, document_id: UUID
) -> Document | None:
    query = select(Document).where(Document.tenant_id == tenant_id, Document.id == document_id)
    return await session.scalar(query)


async def get_document_content(
    session: AsyncSession, tenant_id: UUID, document_id: UUID
) -> bytes | None:
    """None, якщо файл уже розібрали або видалили."""
    query = select(Document.content).where(
        Document.tenant_id == tenant_id, Document.id == document_id
    )
    return await session.scalar(query)


async def delete_document(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> bool:
    """Разом із фрагментами. False, якщо в цьому бізнесі такого документа немає."""
    deleted = await session.scalar(
        delete(Document)
        .where(Document.tenant_id == tenant_id, Document.id == document_id)
        .returning(Document.id)
    )
    return deleted is not None


async def delete_failed_document(
    session: AsyncSession, tenant_id: UUID, *, content_hash: str
) -> None:
    await session.execute(
        delete(Document).where(
            Document.tenant_id == tenant_id,
            Document.content_hash == content_hash,
            Document.status == ProcessingStatus.FAILED,
        )
    )


async def replace_content_with_chunks(
    session: AsyncSession, tenant_id: UUID, document_id: UUID, texts: Sequence[str]
) -> None:
    """Прибирає сам файл і зберігає фрагменти. Нічого не робить, якщо це вже зроблено."""
    replaced = await session.scalar(
        update(Document)
        .where(
            Document.tenant_id == tenant_id,
            Document.id == document_id,
            Document.content.is_not(None),
        )
        .values(content=None)
        .returning(Document.id)
    )
    if replaced is None:
        return
    await session.execute(
        insert(Chunk),
        [
            {"tenant_id": tenant_id, "document_id": document_id, "position": number, "text": text}
            for number, text in enumerate(texts)
        ],
    )


async def list_chunks_without_vector(
    session: AsyncSession, tenant_id: UUID, document_id: UUID, *, limit: int
) -> list[Chunk]:
    query = (
        select(Chunk)
        .where(
            Chunk.tenant_id == tenant_id,
            Chunk.document_id == document_id,
            Chunk.embedding_model.is_(None),
        )
        .order_by(Chunk.position)
        .limit(limit)
    )
    return list(await session.scalars(query))


async def save_chunk_vector(
    session: AsyncSession, tenant_id: UUID, chunk_id: UUID, *, vector: list[float], model: str
) -> bool:
    """False, якщо документ уже видалили."""
    saved = await session.scalar(
        update(Chunk)
        .where(Chunk.tenant_id == tenant_id, Chunk.id == chunk_id)
        .values(embedding=vector, embedding_model=model)
        .returning(Chunk.id)
    )
    return saved is not None


async def mark_document_ready(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    await session.execute(
        update(Document)
        .where(
            Document.tenant_id == tenant_id,
            Document.id == document_id,
            Document.status == ProcessingStatus.PROCESSING,
        )
        .values(status=ProcessingStatus.READY)
    )


async def mark_document_failed(
    session: AsyncSession, tenant_id: UUID, document_id: UUID, failure: DocumentFailure
) -> None:
    """Прибирає і файл, і фрагменти: пошук не повинен знаходити пів документа."""
    failed = await session.scalar(
        update(Document)
        .where(
            Document.tenant_id == tenant_id,
            Document.id == document_id,
            Document.status == ProcessingStatus.PROCESSING,
        )
        .values(status=ProcessingStatus.FAILED, failure=failure, content=None)
        .returning(Document.id)
    )
    if failed is not None:
        await session.execute(
            delete(Chunk).where(Chunk.tenant_id == tenant_id, Chunk.document_id == document_id)
        )
