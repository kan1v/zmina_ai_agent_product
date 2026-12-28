from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body_limit import MAX_BODY_BYTES
from app.core.db import get_session
from app.modules.accounts.access import CurrentAdmin
from app.modules.catalog import service
from app.modules.catalog.models import Product
from app.modules.catalog.schemas import ImportResponse, ProductResponse

router = APIRouter(prefix="/catalog", tags=["Каталог"])

# Разом із файлом надходить трохи службового тексту.
BODY_LIMITS = {f"{router.prefix}/import": service.MAX_FILE_BYTES + MAX_BODY_BYTES}

DbSession = Annotated[AsyncSession, Depends(get_session)]


@router.post("/import", response_model=ImportResponse)
async def import_products(
    file: UploadFile, admin: CurrentAdmin, session: DbSession, full: bool = False
) -> service.ImportResult:
    """Додає й оновлює товари з CSV за артикулом. Колонки: артикул, назва, ціна, категорія,
    опис, наявність. full=true — це повний прайс: товари, яких у ньому немає, стають відсутніми.
    """
    return await service.import_products(session, admin.tenant_id, await file.read(), full=full)


@router.get("/products", response_model=list[ProductResponse])
async def list_products(
    admin: CurrentAdmin, session: DbSession, after: UUID | None = None
) -> list[Product]:
    """До 100 товарів. Щоб отримати наступні, передайте в after id останнього."""
    return await service.list_products(session, admin.tenant_id, after=after)


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(product_id: UUID, admin: CurrentAdmin, session: DbSession) -> None:
    await service.delete_product(session, admin.tenant_id, product_id)
