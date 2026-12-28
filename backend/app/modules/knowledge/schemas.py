from uuid import UUID

from pydantic import BaseModel, ConfigDict, computed_field

from app.core.fields import LongLine, Paragraphs
from app.core.processing import ProcessingStatus
from app.modules.knowledge.models import DocumentFailure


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


# Що показати людині: що сталося і що з цим робити.
FAILURE_MESSAGES = {
    DocumentFailure.UNSUPPORTED: "Підтримуємо лише PDF, DOCX і TXT",
    DocumentFailure.PASSWORD: "Файл захищений паролем. Зніміть пароль і завантажте знову",
    DocumentFailure.BROKEN: "Файл пошкоджений. Збережіть його заново й завантажте ще раз",
    DocumentFailure.NO_TEXT: "У файлі немає тексту. Скани й фото поки не розпізнаємо",
    DocumentFailure.TOO_LONG: "У файлі забагато тексту. Розділіть його на кілька менших",
    DocumentFailure.TOO_HEAVY: "Файл заскладний для обробки. Спробуйте зберегти його як TXT",
    DocumentFailure.INTERNAL: "Сталася помилка на нашому боці. Завантажте файл ще раз",
}


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    size: int
    status: ProcessingStatus
    failure: DocumentFailure | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def failure_message(self) -> str | None:
        return FAILURE_MESSAGES[self.failure] if self.failure else None
