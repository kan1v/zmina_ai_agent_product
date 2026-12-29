"""Обхід сайту. Працює підходами: прочитане лежить у site_pages, тому після збою продовжуємо."""

import asyncio
import re
from collections import Counter
from collections.abc import Sequence
from time import monotonic
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.integrations.text_extraction import Limits
from app.integrations.website import Page, PageError, PageLimits, PageProblem, Website
from app.modules.knowledge import repository
from app.modules.knowledge.chunking import split_text
from app.modules.knowledge.models import DocumentFailure

MAX_PAGES = get_settings().max_site_pages
MAX_CHARS = get_settings().max_document_chars
PAGE_LIMITS = PageLimits(
    seconds=get_settings().page_seconds,
    max_bytes=get_settings().max_page_mb * 1024 * 1024,
    parsing=Limits(
        seconds=get_settings().extraction_seconds,
        memory_mb=get_settings().extraction_memory_mb,
        # Одна сторінка-простирадло не повинна забрати весь ліміт сайту.
        max_chars=50_000,
    ),
)
# Скільки адрес одного сайту пам'ятаємо.
MAX_FOUND = 1000
# Скільки читаємо, перш ніж пропустити вперед інших.
SECONDS_PER_TURN = 20
# Не навантажуємо чужий сайт.
PAUSE_SECONDS = 0.5
# Рядок, який є менш як на трьох сторінках, не вважаємо меню чи підвалом.
MIN_REPEATS = 3

FAILURES = {
    PageProblem.UNAVAILABLE: DocumentFailure.SITE_UNAVAILABLE,
    PageProblem.MOVED: DocumentFailure.SITE_MOVED,
    PageProblem.FORBIDDEN: DocumentFailure.SITE_FORBIDDEN,
}

logger = structlog.get_logger()


class SiteError(Exception):
    """Сайт прочитати не вдалося. Винен сайт, тому повторювати немає сенсу."""

    def __init__(self, failure: DocumentFailure) -> None:
        super().__init__(failure.value)
        self.failure = failure


async def read_turn(session: AsyncSession, tenant_id: UUID, site_id: UUID, *, start: str) -> bool:
    """Читає кілька сторінок. True, коли сайт прочитано й поділено на фрагменти."""
    deadline = monotonic() + SECONDS_PER_TURN
    async with Website(PAGE_LIMITS) as website:
        while url := await repository.next_site_page(
            session, tenant_id, site_id, max_pages=MAX_PAGES, max_chars=MAX_CHARS
        ):
            # Звільняє з'єднання з базою, поки чекаємо на сайт.
            await session.commit()
            page = None
            try:
                page = await website.read(url)
            except PageError as error:
                if url == start:
                    raise SiteError(FAILURES[error.problem]) from None
                logger.info("page_skipped", problem=error.problem.value)
            await _save(session, tenant_id, site_id, url, page)

            if monotonic() >= deadline:
                return False
            await asyncio.sleep(PAUSE_SECONDS)

    await _finish(session, tenant_id, site_id)
    return True


async def _save(
    session: AsyncSession, tenant_id: UUID, site_id: UUID, url: str, page: Page | None
) -> None:
    # Сайт могли видалити, поки ми читали сторінку.
    if await repository.lock_document(session, tenant_id, site_id):
        if page is None or page.url != url:
            await repository.save_site_page(session, tenant_id, site_id, url=url, text=None)
        # Після переадресації сторінка може виявитися вже прочитаною.
        if page and await repository.save_site_page(
            session, tenant_id, site_id, url=page.url, text=page.text
        ):
            await repository.count_read_page(session, tenant_id, site_id, size=page.size)
            await repository.add_found_pages(
                session, tenant_id, site_id, page.links, max_found=MAX_FOUND
            )
    await session.commit()


async def _finish(session: AsyncSession, tenant_id: UUID, site_id: UUID) -> None:
    if await repository.lock_document(session, tenant_id, site_id):
        # Порожньо, якщо сайт уже поділено на фрагменти і лишилося порахувати вектори.
        if pages := await repository.take_site_pages(session, tenant_id, site_id):
            chunks = await asyncio.to_thread(_split, pages)
            if not chunks:
                raise SiteError(DocumentFailure.SITE_EMPTY)
            await repository.add_chunks(session, tenant_id, site_id, chunks)
    await session.commit()


def _split(pages: Sequence[tuple[str, str]]) -> list[tuple[str | None, str]]:
    # Без тих, що не вдалося відкрити або не встигли прочитати: вони не беруть участі в підрахунку.
    pages = [page for page in pages if page[1]]
    texts = without_repeats([text for _, text in pages])
    return [
        (url, chunk)
        for (url, _), text in zip(pages, texts, strict=True)
        for chunk in split_text(text)
    ]


def without_repeats(pages: Sequence[str]) -> list[str]:
    """Меню, підвал і копії сторінок лишає один раз: інакше пошук знаходив би саме їх."""
    counts = Counter(line for page in pages for line in set(page.split("\n")) if line)
    repeated = {
        line for line, count in counts.items() if count >= MIN_REPEATS and count > len(pages) / 2
    }
    seen_lines: set[str] = set()
    seen_pages: set[str] = set()
    result = []
    for page in pages:
        lines = page.split("\n")
        text = "\n".join(line for line in lines if line not in seen_lines)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        result.append("" if text in seen_pages else text)
        seen_lines |= repeated.intersection(lines)
        seen_pages.add(text)
    return result
