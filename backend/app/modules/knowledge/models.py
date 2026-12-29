from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, one_of
from app.core.processing import ProcessingStatus
from app.integrations.embeddings import EMBEDDING_SIZE


class DocumentFailure(StrEnum):
    """Чому файл або сайт не вдалося обробити. INTERNAL — помилка наша, решта — ні."""

    UNSUPPORTED = "unsupported"
    PASSWORD = "password"  # noqa: S105  # назва причини, а не пароль
    BROKEN = "broken"
    NO_TEXT = "no_text"
    TOO_LONG = "too_long"
    TOO_HEAVY = "too_heavy"
    SITE_UNAVAILABLE = "site_unavailable"
    SITE_MOVED = "site_moved"
    SITE_FORBIDDEN = "site_forbidden"
    SITE_EMPTY = "site_empty"
    INTERNAL = "internal"


class FaqEntry(Base):
    """Запитання з готовою відповіддю, яку написав сам бізнес."""

    __tablename__ = "faq"
    __table_args__ = (
        # Вектори різних моделей не порівнюють, тому вектор без назви моделі марний.
        CheckConstraint(
            "(embedding IS NULL) = (embedding_model IS NULL)", name="embedding_has_model"
        ),
        Index(None, "tenant_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    status: Mapped[ProcessingStatus] = mapped_column(
        one_of(ProcessingStatus, "status"), default=ProcessingStatus.PROCESSING
    )
    # Великий і потрібен лише для пошуку, тому разом із записом не читаємо.
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_SIZE), deferred=True, deferred_raiseload=True
    )
    embedding_model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Document(Base):
    """Файл, який завантажив бізнес."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("(status = 'failed') = (failure IS NOT NULL)", name="failed_has_reason"),
        CheckConstraint("(url IS NULL) = (pages IS NULL)", name="site_has_pages"),
        # Той самий файл або сайт удруге лише засмітив би пошук однаковими фрагментами.
        UniqueConstraint("tenant_id", "content_hash"),
        Index(None, "tenant_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    # Адреса сайту, з якої починаємо читати. У файлу її немає.
    url: Mapped[str | None] = mapped_column(Text)
    # Скільки сторінок сайту прочитано.
    pages: Mapped[int | None]
    # Лише напис для людини. Шлях із неї не складаємо, тип файлу за нею не визначаємо.
    name: Mapped[str] = mapped_column(Text)
    size: Mapped[int]
    content_hash: Mapped[str] = mapped_column(Text)
    # Сам файл. Після розбору його тут немає, лишаються фрагменти.
    content: Mapped[bytes | None] = mapped_column(
        LargeBinary, deferred=True, deferred_raiseload=True
    )
    status: Mapped[ProcessingStatus] = mapped_column(
        one_of(ProcessingStatus, "status"), default=ProcessingStatus.PROCESSING
    )
    failure: Mapped[DocumentFailure | None] = mapped_column(one_of(DocumentFailure, "failure"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SitePage(Base):
    """Сторінка сайту, який зараз читаємо. Коли сайт прочитано, рядки зникають."""

    __tablename__ = "site_pages"

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    url: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    is_read: Mapped[bool] = mapped_column(default=False)
    # Порожній і в тих прочитаних, які не вдалося відкрити.
    text: Mapped[str | None] = mapped_column(Text)


class Chunk(Base):
    """Частина тексту документа. Пошук знаходить саме її."""

    __tablename__ = "chunks"
    __table_args__ = (
        CheckConstraint(
            "(embedding IS NULL) = (embedding_model IS NULL)", name="embedding_has_model"
        ),
        UniqueConstraint("document_id", "position"),
        Index(None, "tenant_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    position: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    # Сторінка сайту, з якої цей текст.
    url: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_SIZE), deferred=True, deferred_raiseload=True
    )
    embedding_model: Mapped[str | None] = mapped_column(Text)
