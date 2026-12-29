from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.body_limit import MAX_BODY_BYTES
from app.core.db import get_session
from app.modules.accounts.access import CurrentAdmin
from app.modules.knowledge import service
from app.modules.knowledge.models import Document, FaqEntry
from app.modules.knowledge.schemas import (
    CreateFaqRequest,
    CreateSiteRequest,
    DocumentResponse,
    FaqResponse,
    UpdateFaqRequest,
)

router = APIRouter(prefix="/knowledge", tags=["Знання"])

# Разом із файлом надходить трохи службового тексту.
BODY_LIMITS = {f"{router.prefix}/documents": service.MAX_FILE_BYTES + MAX_BODY_BYTES}

DbSession = Annotated[AsyncSession, Depends(get_session)]


@router.post("/faq", status_code=status.HTTP_201_CREATED, response_model=FaqResponse)
async def create_faq(body: CreateFaqRequest, admin: CurrentAdmin, session: DbSession) -> FaqEntry:
    """Додає запитання з відповіддю. Вектор рахується у фоні: processing, потім ready."""
    return await service.create_faq(
        session, admin.tenant_id, question=body.question, answer=body.answer
    )


@router.get("/faq", response_model=list[FaqResponse])
async def list_faq(
    admin: CurrentAdmin, session: DbSession, after: UUID | None = None
) -> list[FaqEntry]:
    """До 100 записів. Щоб отримати наступні, передайте в after id останнього."""
    return await service.list_faq(session, admin.tenant_id, after=after)


@router.patch("/faq/{faq_id}", response_model=FaqResponse)
async def update_faq(
    faq_id: UUID, body: UpdateFaqRequest, admin: CurrentAdmin, session: DbSession
) -> FaqEntry:
    """Змінює запитання або відповідь. Після стану failed повторне збереження пробує знову."""
    return await service.update_faq(
        session, admin.tenant_id, faq_id, question=body.question, answer=body.answer
    )


@router.delete("/faq/{faq_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_faq(faq_id: UUID, admin: CurrentAdmin, session: DbSession) -> None:
    await service.delete_faq(session, admin.tenant_id, faq_id)


@router.post("/documents", status_code=status.HTTP_201_CREATED, response_model=DocumentResponse)
async def upload_document(file: UploadFile, admin: CurrentAdmin, session: DbSession) -> Document:
    """Приймає PDF, DOCX або TXT. Текст готуємо у фоні: processing, потім ready або failed."""
    return await service.create_document(
        session, admin.tenant_id, name=file.filename, content=await file.read()
    )


@router.post("/sites", status_code=status.HTTP_201_CREATED, response_model=DocumentResponse)
async def add_site(body: CreateSiteRequest, admin: CurrentAdmin, session: DbSession) -> Document:
    """Приймає адресу сайту. Сторінки читаємо у фоні, стан видно серед документів."""
    return await service.create_site(session, admin.tenant_id, url=body.url)


@router.get("/documents", response_model=list[DocumentResponse])
async def list_documents(
    admin: CurrentAdmin, session: DbSession, after: UUID | None = None
) -> list[Document]:
    """До 100 записів. Щоб отримати наступні, передайте в after id останнього."""
    return await service.list_documents(session, admin.tenant_id, after=after)


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: UUID, admin: CurrentAdmin, session: DbSession) -> None:
    await service.delete_document(session, admin.tenant_id, document_id)
