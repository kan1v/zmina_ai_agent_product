from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.core.fields import LongLine, Paragraphs
from app.modules.knowledge.models import ProcessingStatus


class CreateFaqRequest(BaseModel):
    question: LongLine
    answer: Paragraphs


class UpdateFaqRequest(BaseModel):
    """Поле, якого немає в запиті, не змінюється."""

    question: LongLine | None = None
    answer: Paragraphs | None = None


class FaqResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    question: str
    answer: str
    status: ProcessingStatus
