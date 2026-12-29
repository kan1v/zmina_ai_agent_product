import asyncio
import re
from datetime import timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, TooLargeError
from app.core.processing import ProcessingStatus
from app.core.queue import enqueue_ingestion
from app.core.rate_limit import Limit, count_attempt
from app.core.text import one_line
from app.integrations.embeddings import get_embedder
from app.integrations.text_extraction import ExtractionError, Limits, extract_text
from app.integrations.web_address import readable_site_name, site_name
from app.modules.knowledge import repository, site_reading
from app.modules.knowledge.chunking import split_text
from app.modules.knowledge.models import Document, DocumentFailure, FaqEntry

MAX_FAQ = get_settings().max_faq_per_tenant
FAQ_PAGE = 100

MAX_DOCUMENTS = get_settings().max_documents_per_tenant
MAX_FILE_BYTES = get_settings().max_file_mb * 1024 * 1024
EXTRACTION_LIMITS = Limits(
    seconds=get_settings().extraction_seconds,
    memory_mb=get_settings().extraction_memory_mb,
    max_chars=get_settings().max_document_chars,
)
ADD_SITE_LIMIT = Limit("add_site", get_settings().sites_per_hour, timedelta(hours=1))
DOCUMENTS_PAGE = 100
MAX_NAME_LENGTH = 200
# Скільки фрагментів рахуємо, перш ніж пропустити вперед інших.
CHUNKS_PER_TURN = 20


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


async def create_document(
    session: AsyncSession, tenant_id: UUID, *, name: str | None, content: bytes
) -> Document:
    if len(content) > MAX_FILE_BYTES:
        limit = MAX_FILE_BYTES // 1024 // 1024
        raise TooLargeError("file_too_large", f"Файл завеликий. Можна до {limit} МБ")

    content_hash = sha256(content).hexdigest()
    await _make_room(session, tenant_id, content_hash)
    document = await repository.create_document(
        session, tenant_id, name=_clean_name(name), content=content, content_hash=content_hash
    )
    if document is None:
        raise ConflictError("document_exists", "Цей файл уже завантажено")
    await _enqueue_document(session, tenant_id, document.id)
    await session.commit()
    return document


async def create_site(session: AsyncSession, tenant_id: UUID, *, url: str) -> Document:
    """Сайт — це документ, який складається зі сторінок. url уже перевірений."""
    await count_attempt(session, ADD_SITE_LIMIT, str(tenant_id))
    await session.commit()

    content_hash = sha256(f"site:{site_name(url)}".encode()).hexdigest()
    await _make_room(session, tenant_id, content_hash)
    site = await repository.create_site(
        session, tenant_id, name=readable_site_name(url), url=url, content_hash=content_hash
    )
    if site is None:
        raise ConflictError("site_exists", "Цей сайт уже додано")
    await _enqueue_document(session, tenant_id, site.id)
    await session.commit()
    return site


async def _make_room(session: AsyncSession, tenant_id: UUID, content_hash: str) -> None:
    """Невдалий файл або сайт додають ще раз: новий займає його місце."""
    await repository.delete_failed_document(session, tenant_id, content_hash=content_hash)
    if await repository.count_documents(session, tenant_id) >= MAX_DOCUMENTS:
        raise ConflictError("documents_limit", f"Можна зберегти до {MAX_DOCUMENTS} файлів і сайтів")


async def list_documents(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None = None
) -> list[Document]:
    return await repository.list_documents(session, tenant_id, after=after, limit=DOCUMENTS_PAGE)


async def delete_document(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    if not await repository.delete_document(session, tenant_id, document_id):
        raise NotFoundError("document_not_found", "Такого файлу немає")
    await session.commit()


async def process_document(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    """Читає файл або сайт і рахує вектори. Після збою продовжує з того місця, де зупинився."""
    document = await repository.get_document(session, tenant_id, document_id)
    # Файл видалили, або його вже обробило інше завдання.
    if document is None or document.status != ProcessingStatus.PROCESSING:
        return
    content = await repository.get_document_content(session, tenant_id, document_id)
    # Звільняє з'єднання з базою на час довгої роботи. Так само робимо і нижче.
    await session.commit()

    if document.url is not None:
        try:
            finished = await site_reading.read_turn(
                session, tenant_id, document_id, start=document.url
            )
        except site_reading.SiteError as error:
            await mark_document_failed(session, tenant_id, document_id, error.failure)
            return
        if not finished:
            # Стаємо в кінець черги, щоб великий сайт не затримував інших.
            await _enqueue_document(session, tenant_id, document_id)
            await session.commit()
            return

    if content is not None:
        try:
            text = await extract_text(content, EXTRACTION_LIMITS)
        except ExtractionError as error:
            await mark_document_failed(
                session, tenant_id, document_id, DocumentFailure(error.problem)
            )
            return
        # В окремому потоці: довгий текст не повинен зупиняти решту завдань воркера.
        chunks = await asyncio.to_thread(split_text, text)
        await repository.replace_content_with_chunks(session, tenant_id, document_id, chunks)
        await session.commit()

    await _embed_chunks(session, tenant_id, document_id)


async def _embed_chunks(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    chunks = await repository.list_chunks_without_vector(
        session, tenant_id, document_id, limit=CHUNKS_PER_TURN
    )
    await session.commit()

    embedder = get_embedder()
    for chunk in chunks:
        [vector] = await embedder.embed_documents([chunk.text])
        saved = await repository.save_chunk_vector(
            session, tenant_id, chunk.id, vector=vector, model=embedder.model
        )
        await session.commit()
        if not saved:  # документ видалили
            return

    if len(chunks) == CHUNKS_PER_TURN:
        # Можливо, є ще. Стаємо в кінець черги, щоб довгий документ не затримував інших.
        await _enqueue_document(session, tenant_id, document_id)
    else:
        await repository.mark_document_ready(session, tenant_id, document_id)
    await session.commit()


async def mark_document_failed(
    session: AsyncSession, tenant_id: UUID, document_id: UUID, failure: DocumentFailure
) -> None:
    await repository.mark_document_failed(session, tenant_id, document_id, failure)
    await session.commit()


def _clean_name(name: str | None) -> str:
    """Назва для показу: без шляху, службових символів і зайвої довжини."""
    last_part = re.split(r"[/\\]", name or "")[-1]
    return one_line(last_part)[:MAX_NAME_LENGTH].strip() or "Без назви"


async def _enqueue_document(session: AsyncSession, tenant_id: UUID, document_id: UUID) -> None:
    await _enqueue(
        session, "knowledge.process_document", tenant_id, document_id, document_id=str(document_id)
    )


async def _enqueue_vector(session: AsyncSession, entry: FaqEntry) -> None:
    """Кожен запис зі станом «Обробляється» має завдання. Друге зайве, але безпечне."""
    await _enqueue(session, "knowledge.embed_faq", entry.tenant_id, entry.id, faq_id=str(entry.id))


async def _enqueue(
    session: AsyncSession, task_name: str, tenant_id: UUID, item_id: UUID, **ids: str
) -> None:
    waiting = await repository.count_other_processing(session, tenant_id, item_id)
    await enqueue_ingestion(session, task_name, tenant_id, waiting=waiting, **ids)


def _faq_not_found() -> NotFoundError:
    return NotFoundError("faq_not_found", "Такого запитання немає")
