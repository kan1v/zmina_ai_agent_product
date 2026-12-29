import json
import os
import re
import subprocess
import sys

import pytest
from pydantic import ValidationError

from app.core.config import BACKEND_DIR, Settings

LIMITS = {
    "LOGIN_ATTEMPTS_PER_EMAIL": 11,
    "LOGIN_ATTEMPTS_PER_IP": 51,
    "REGISTER_ATTEMPTS_PER_IP": 12,
    "ACCEPT_INVITE_ATTEMPTS_PER_IP": 21,
    "SESSION_DAYS": 15,
    "INVITE_DAYS": 4,
    "MAX_HASHES": 41,
    "REPLIES_CONCURRENCY": 22,
    "INGESTION_CONCURRENCY": 5,
    "EMBEDDING_THREADS": 3,
    "MAX_FAQ_PER_TENANT": 501,
    "MAX_DOCUMENTS_PER_TENANT": 101,
    "MAX_FILE_MB": 11,
    "MAX_PRODUCTS_PER_TENANT": 5001,
    "PRICE_LIST_PROCESSES": 3,
    "MAX_PRICE_LISTS": 9,
    "MAX_DOCUMENT_CHARS": 500_001,
    "SITES_PER_HOUR": 21,
    "MAX_SITE_PAGES": 51,
    "MAX_PAGE_MB": 3,
    "PAGE_SECONDS": 16,
    "EXTRACTION_SECONDS": 61,
    "EXTRACTION_MEMORY_MB": 513,
    "JOB_RETRIES": 6,
    "FINISHED_JOBS_DAYS": 8,
}

PRINT_LIMITS_IN_USE = """
import json
from app import worker
from app.core import retry, security
from app.core.queue import Queue
from app.integrations import embeddings
from app.modules.accounts import service
from app.modules.catalog import price_list_reader
from app.modules.catalog import service as catalog
from app.modules.knowledge import service as knowledge
from app.modules.knowledge import site_reading
from app.modules.system import tasks
print(json.dumps({
    "LOGIN_ATTEMPTS_PER_EMAIL": service.LOGIN_LIMIT.attempts,
    "LOGIN_ATTEMPTS_PER_IP": service.LOGIN_IP_LIMIT.attempts,
    "REGISTER_ATTEMPTS_PER_IP": service.REGISTER_LIMIT.attempts,
    "ACCEPT_INVITE_ATTEMPTS_PER_IP": service.ACCEPT_IP_LIMIT.attempts,
    "SESSION_DAYS": service.SESSION_LIFETIME.days,
    "INVITE_DAYS": service.INVITE_LIFETIME.days,
    "MAX_HASHES": security.MAX_HASHES,
    "REPLIES_CONCURRENCY": worker.CONCURRENCY[Queue.REPLIES],
    "INGESTION_CONCURRENCY": worker.CONCURRENCY[Queue.INGESTION],
    "EMBEDDING_THREADS": embeddings.THREADS,
    "MAX_FAQ_PER_TENANT": knowledge.MAX_FAQ,
    "MAX_DOCUMENTS_PER_TENANT": knowledge.MAX_DOCUMENTS,
    "MAX_FILE_MB": knowledge.MAX_FILE_BYTES / 1024 / 1024,
    "MAX_PRODUCTS_PER_TENANT": catalog.MAX_PRODUCTS,
    "PRICE_LIST_PROCESSES": price_list_reader.PROCESSES,
    "MAX_PRICE_LISTS": price_list_reader.MAX_FILES,
    "MAX_DOCUMENT_CHARS": knowledge.EXTRACTION_LIMITS.max_chars,
    "SITES_PER_HOUR": knowledge.ADD_SITE_LIMIT.attempts,
    "MAX_SITE_PAGES": site_reading.MAX_PAGES,
    "MAX_PAGE_MB": site_reading.PAGE_LIMITS.max_bytes / 1024 / 1024,
    "PAGE_SECONDS": site_reading.PAGE_LIMITS.seconds,
    "EXTRACTION_SECONDS": knowledge.EXTRACTION_LIMITS.seconds,
    "EXTRACTION_MEMORY_MB": knowledge.EXTRACTION_LIMITS.memory_mb,
    "JOB_RETRIES": retry.MAX_RETRIES,
    "FINISHED_JOBS_DAYS": tasks.FINISHED_JOBS_HOURS / 24,
}))
"""


def test_limits_from_environment_are_used_by_the_application() -> None:
    # Окремий процес: застосунок читає налаштування один раз, під час запуску.
    result = subprocess.run(  # noqa: S603  # запускаємо власний код із сталим текстом
        [sys.executable, "-c", PRINT_LIMITS_IN_USE],
        cwd=BACKEND_DIR,
        env=os.environ | {name: str(value) for name, value in LIMITS.items()},
        capture_output=True,
        text=True,
        check=True,
    )

    assert json.loads(result.stdout) == LIMITS


@pytest.mark.parametrize("name", LIMITS)
@pytest.mark.parametrize("value", ["0", "-1", "багато"])
def test_wrong_limit_stops_the_start_and_names_the_setting(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError, match=name.lower()):
        Settings()


@pytest.mark.parametrize("name", ["SESSION_DAYS", "INVITE_DAYS"])
def test_lifetime_cannot_be_endless(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "100000")

    with pytest.raises(ValidationError, match=name.lower()):
        Settings()


def test_settings_error_does_not_show_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "таємниця")
    monkeypatch.delenv("POSTGRES_DB")

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)

    assert "postgres_db" in str(error.value)
    assert "таємниця" not in str(error.value)


def test_env_example_shows_the_real_defaults() -> None:
    example = (BACKEND_DIR.parent / ".env.example").read_text(encoding="utf-8")
    shown = {name: int(value) for name, value in re.findall(r"^# ([A-Z_]+)=(\d+)$", example, re.M)}

    assert shown == {name: Settings.model_fields[name.lower()].default for name in LIMITS}
