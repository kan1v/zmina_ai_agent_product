from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.processing import ProcessingStatus
from app.modules.catalog.models import Product


async def try_lock_catalog(session: AsyncSession, tenant_id: UUID) -> bool:
    """До commit() ніхто інший не змінить каталог бізнесу. False, якщо його вже змінюють."""
    return bool(await session.scalar(select(func.pg_try_advisory_xact_lock(_lock_id(tenant_id)))))


async def lock_catalog(session: AsyncSession, tenant_id: UUID) -> None:
    """Те саме, але чекає на свою чергу."""
    await session.execute(select(func.pg_advisory_xact_lock(_lock_id(tenant_id))))


def _lock_id(tenant_id: UUID) -> int:
    # PostgreSQL блокує за цілим числом на 8 байтів. Беремо випадкову частину UUID.
    return int.from_bytes(tenant_id.bytes[8:], signed=True)


async def get_all_by_sku(session: AsyncSession, tenant_id: UUID) -> dict[str, Product]:
    """Усі товари бізнесу. До commit() їх не змінить ні воркер, ні видалення."""
    products = await session.scalars(
        select(Product).where(Product.tenant_id == tenant_id).with_for_update()
    )
    return {product.sku: product for product in products}


async def list_products(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None, limit: int
) -> list[Product]:
    """У порядку додавання: UUID v7 зростають із часом."""
    query = select(Product).where(Product.tenant_id == tenant_id).order_by(Product.id).limit(limit)
    if after is not None:
        query = query.where(Product.id > after)
    return list(await session.scalars(query))


async def delete_product(session: AsyncSession, tenant_id: UUID, product_id: UUID) -> bool:
    """False, якщо в цьому бізнесі такого товару немає."""
    deleted = await session.scalar(
        delete(Product)
        .where(Product.tenant_id == tenant_id, Product.id == product_id)
        .returning(Product.id)
    )
    return deleted is not None


async def list_processing(session: AsyncSession, tenant_id: UUID, *, limit: int) -> list[Product]:
    """Товари, які ще чекають на вектор."""
    query = (
        select(Product)
        .where(Product.tenant_id == tenant_id, Product.status == ProcessingStatus.PROCESSING)
        .order_by(Product.id)
        .limit(limit)
    )
    return list(await session.scalars(query))


async def save_vector(
    session: AsyncSession,
    tenant_id: UUID,
    product_id: UUID,
    *,
    text_hash: str,
    vector: list[float],
    model: str,
) -> None:
    """Зберігає вектор саме цього тексту. Якщо текст уже інший, нічого не робить."""
    await session.execute(
        update(Product)
        .where(
            Product.tenant_id == tenant_id,
            Product.id == product_id,
            Product.text_hash == text_hash,
        )
        .values(embedding=vector, embedding_model=model, status=ProcessingStatus.READY)
    )


async def mark_failed(
    session: AsyncSession, tenant_id: UUID, product_id: UUID, *, text_hash: str
) -> None:
    """Позначає, що модель не впоралася саме з цим текстом. Новий текст ще не пробували."""
    await session.execute(
        update(Product)
        .where(
            Product.tenant_id == tenant_id,
            Product.id == product_id,
            Product.text_hash == text_hash,
            Product.status == ProcessingStatus.PROCESSING,
        )
        .values(status=ProcessingStatus.FAILED)
    )
