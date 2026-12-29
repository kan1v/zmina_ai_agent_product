from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, computed_field

from app.core.fields import LongLine, Paragraphs
from app.core.processing import ProcessingStatus
from app.integrations.web_address import parse_site_address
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


def _site_address(typed: str) -> str:
    address = parse_site_address(typed)
    if address is None:
        raise ValueError("це не адреса сайту")
    return address


class CreateSiteRequest(BaseModel):
    url: Annotated[str, AfterValidator(_site_address)]


# Що показати людині: що сталося і що з цим робити.
FAILURE_MESSAGES = {
    DocumentFailure.UNSUPPORTED: "Підтримуємо лише PDF, DOCX і TXT",
    DocumentFailure.PASSWORD: "Файл захищений паролем. Зніміть пароль і завантажте знову",
    DocumentFailure.BROKEN: "Файл пошкоджений. Збережіть його заново й завантажте ще раз",
    DocumentFailure.NO_TEXT: "У файлі немає тексту. Скани й фото поки не розпізнаємо",
    DocumentFailure.TOO_LONG: "У файлі забагато тексту. Розділіть його на кілька менших",
    DocumentFailure.TOO_HEAVY: "Файл заскладний для обробки. Спробуйте зберегти його як TXT",
    DocumentFailure.SITE_UNAVAILABLE: (
        "Не вдалося відкрити сайт. Перевірте адресу: сторінка має відкриватися без пароля"
        " і перевірки «Я не робот»"
    ),
    DocumentFailure.SITE_MOVED: "Ця адреса веде на інший сайт. Додайте його адресу",
    DocumentFailure.SITE_FORBIDDEN: (
        "Сайт забороняє програмам читати сторінки. Змініть це у файлі robots.txt"
    ),
    DocumentFailure.SITE_EMPTY: (
        "На сайті немає тексту. Можливо, він з'являється лише в браузері. Додайте його файлом"
    ),
    DocumentFailure.INTERNAL: "Сталася помилка на нашому боці. Додайте ще раз",
}


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    # Лише для сайту: звідки почали і скільки сторінок уже прочитано.
    url: str | None
    pages: int | None
    size: int
    status: ProcessingStatus
    failure: DocumentFailure | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def failure_message(self) -> str | None:
        return FAILURE_MESSAGES[self.failure] if self.failure else None
