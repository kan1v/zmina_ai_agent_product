from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, one_of
from app.core.processing import ProcessingStatus
from app.integrations.embeddings import EMBEDDING_SIZE


class Product(Base):
    """Товар або послуга з прайсу."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "(embedding IS NULL) = (embedding_model IS NULL)", name="embedding_has_model"
        ),
        CheckConstraint("price >= 0", name="price_not_negative"),
        # Артикул — ім'я товару в межах бізнесу. В іншого бізнесу може бути такий самий.
        UniqueConstraint("tenant_id", "sku"),
        Index(None, "tenant_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.uuidv7())
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    sku: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    # У гривнях. None — ціни в прайсі немає, її треба уточнити.
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    in_stock: Mapped[bool]
    # Відбиток тексту, за яким рахується вектор. Показує, чи змінився текст.
    text_hash: Mapped[str] = mapped_column(Text)
    status: Mapped[ProcessingStatus] = mapped_column(one_of(ProcessingStatus, "status"))
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_SIZE), deferred=True, deferred_raiseload=True
    )
    embedding_model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def text(self) -> str:
        """Те, за чим товар шукають. Ціна й наявність змінюються часто, тому їх тут немає."""
        return "\n".join(filter(None, (self.name, self.category, self.description)))
