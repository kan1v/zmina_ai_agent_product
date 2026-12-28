from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, TooLargeError
from app.core.processing import ProcessingStatus
from app.core.queue import enqueue_ingestion
from app.integrations.embeddings import get_embedder
from app.modules.catalog import repository
from app.modules.catalog.models import Product
from app.modules.catalog.price_list import Row, RowError
from app.modules.catalog.price_list_reader import import_in_progress, read_in_process

MAX_PRODUCTS = get_settings().max_products_per_tenant
MAX_FILE_BYTES = get_settings().max_file_mb * 1024 * 1024
PRODUCTS_PAGE = 100
ERRORS_SHOWN = 100
# Скільки товарів рахуємо, перш ніж пропустити вперед інших.
PRODUCTS_PER_TURN = 20


class ProductFailedError(Exception):
    """Модель не впоралася з цим товаром."""

    def __init__(self, product: Product) -> None:
        super().__init__(product.id)
        self.product = product


@dataclass
class ImportResult:
    failed: int
    errors: list[RowError]
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    marked_absent: int = 0


async def import_products(
    session: AsyncSession, tenant_id: UUID, content: bytes, *, full: bool
) -> ImportResult:
    """Додає й оновлює товари з CSV. full — це повний прайс: решту позначає відсутніми."""
    if len(content) > MAX_FILE_BYTES:
        limit = MAX_FILE_BYTES // 1024 // 1024
        raise TooLargeError("file_too_large", f"Файл завеликий. Можна до {limit} МБ")
    # Звільняє з'єднання з базою, поки читаємо файл.
    await session.commit()
    price_list = await read_in_process(tenant_id, content, max_rows=MAX_PRODUCTS)

    if not await repository.try_lock_catalog(session, tenant_id):
        raise import_in_progress()
    saved = await repository.get_all_by_sku(session, tenant_id)
    # Поки такі товари є, для них є й завдання. Друге лише додало б роботи.
    has_job = any(product.status == ProcessingStatus.PROCESSING for product in saved.values())

    result = ImportResult(len(price_list.errors), price_list.errors[:ERRORS_SHOWN])
    for row in price_list.rows:
        product = saved.get(row.sku)
        if product is None:
            session.add(_new_product(tenant_id, row))
            result.created += 1
        elif _update(product, row):
            result.updated += 1
        else:
            result.unchanged += 1
    if len(saved) + result.created > MAX_PRODUCTS:
        raise ConflictError("products_limit", f"Можна зберегти до {MAX_PRODUCTS} товарів")

    # Якщо в прайсі є помилки, товару могло не бути лише через одруківку. Не ризикуємо.
    if full and not price_list.errors:
        in_file = {row.sku for row in price_list.rows}
        for sku, product in saved.items():
            if product.in_stock and sku not in in_file:
                product.in_stock = False
                result.marked_absent += 1

    await session.flush()
    if not has_job:
        await _enqueue_vectors(session, tenant_id)
    await session.commit()
    return result


async def list_products(
    session: AsyncSession, tenant_id: UUID, *, after: UUID | None = None
) -> list[Product]:
    return await repository.list_products(session, tenant_id, after=after, limit=PRODUCTS_PAGE)


async def delete_product(session: AsyncSession, tenant_id: UUID, product_id: UUID) -> None:
    if not await repository.delete_product(session, tenant_id, product_id):
        raise NotFoundError("product_not_found", "Такого товару немає")
    await session.commit()


async def embed_products(session: AsyncSession, tenant_id: UUID) -> None:
    """Рахує вектори наступних товарів бізнесу. Викликає воркер, безпечно запускати повторно."""
    products = await repository.list_processing(session, tenant_id, limit=PRODUCTS_PER_TURN)
    # Звільняє з'єднання з базою, поки працює модель. За цей час товар можуть змінити.
    await session.commit()

    embedder = get_embedder()
    for product in products:
        try:
            [vector] = await embedder.embed_documents([product.text])
        except Exception as error:
            raise ProductFailedError(product) from error
        await repository.save_vector(
            session,
            tenant_id,
            product.id,
            text_hash=product.text_hash,
            vector=vector,
            model=embedder.model,
        )
        await session.commit()

    # Імпорт, який ішов одночасно, не ставив свого завдання, бо бачив наше. Блокування
    # гарантує: або ми побачимо його товари, або він побачить, що нашого завдання вже немає.
    await repository.lock_catalog(session, tenant_id)
    await _enqueue_vectors(session, tenant_id)
    await session.commit()


async def skip_failed_product(
    session: AsyncSession, tenant_id: UUID, failed: Product | None, *, worker_died: bool
) -> None:
    """Викликає воркер, коли спроби закінчилися. Решта товарів обробляється далі.

    failed — None, якщо збій стався не на товарі, наприклад зникла база. Тоді винних немає.
    """
    await repository.lock_catalog(session, tenant_id)
    if failed is None and worker_died:
        # Воркер не встиг сказати, на якому товарі загинув. Товари рахуємо по черзі,
        # тому найімовірніше це перший із тих, що лишилися.
        failed = next(iter(await repository.list_processing(session, tenant_id, limit=1)), None)
    if failed is not None:
        await repository.mark_failed(session, tenant_id, failed.id, text_hash=failed.text_hash)
    await _enqueue_vectors(session, tenant_id)
    await session.commit()


async def _enqueue_vectors(session: AsyncSession, tenant_id: UUID) -> None:
    """Ставить завдання, якщо є товари без вектора. Одне на весь каталог бізнесу."""
    if await repository.list_processing(session, tenant_id, limit=1):
        await enqueue_ingestion(session, "catalog.embed_products", tenant_id, waiting=0)


def _new_product(tenant_id: UUID, row: Row) -> Product:
    # Значення для колонок, яких у файлі може не бути.
    product = Product(tenant_id=tenant_id, sku=row.sku, category="", description="", in_stock=True)
    _update(product, row)
    return product


def _update(product: Product, row: Row) -> bool:
    """Записує поля з файлу. False, якщо нічого не змінилося."""
    changed = False
    for field, value in row.fields.items():
        if getattr(product, field) != value:
            setattr(product, field, value)
            changed = True

    text_hash = sha256(product.text.encode()).hexdigest()
    if text_hash != product.text_hash or product.status == ProcessingStatus.FAILED:
        product.text_hash = text_hash
        # Старий вектор лишається, поки рахується новий: товар не зникає з пошуку.
        product.status = ProcessingStatus.PROCESSING
    return changed
