from enum import StrEnum


class ProcessingStatus(StrEnum):
    """Чи підготував воркер запис для пошуку."""

    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
