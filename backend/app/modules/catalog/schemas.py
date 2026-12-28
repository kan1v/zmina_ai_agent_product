from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.processing import ProcessingStatus


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sku: str
    name: str
    category: str
    description: str
    price: Decimal | None
    in_stock: bool
    status: ProcessingStatus


class RowErrorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    line: int
    message: str


class ImportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    created: int
    updated: int
    unchanged: int
    marked_absent: int
    failed: int
    # Лише перші помилки, усього їх failed.
    errors: list[RowErrorResponse]
