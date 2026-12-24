"""Завантажує файли моделі векторів, якщо їх ще немає. Близько 2,3 ГБ, потрібно один раз.

Запуск: docker compose up models
або:    uv run python -m app.integrations.download_model
"""

import sys
from pathlib import Path

import structlog
from huggingface_hub import snapshot_download

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.integrations import bge_m3

logger = structlog.get_logger()


def download(models_dir: Path) -> None:
    if bge_m3.is_downloaded(models_dir):
        logger.info("model_already_downloaded", model=bge_m3.NAME)
        return

    logger.info("model_download_started", model=bge_m3.NAME)
    # Файл отримує свою назву лише тоді, коли завантажений повністю. Обірване продовжиться.
    snapshot_download(
        bge_m3.REPO,
        revision=bge_m3.REVISION,
        allow_patterns=list(bge_m3.FILES),
        local_dir=bge_m3.model_folder(models_dir),
        token=False,
    )
    logger.info("model_downloaded", model=bge_m3.NAME)


if __name__ == "__main__":
    # Команду запускає і читає людина, тому лог звичайним текстом.
    configure_logging(json=False)
    # Docker передає папку сам: тому контейнеру налаштування й паролі не потрібні.
    download(Path(sys.argv[1]) if len(sys.argv) > 1 else get_settings().models_dir)
