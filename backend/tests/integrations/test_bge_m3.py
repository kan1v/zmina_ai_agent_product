"""Справжня модель. Без завантажених файлів ці перевірки пропускаються."""

import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.config import BACKEND_DIR, get_settings
from app.integrations import bge_m3
from app.integrations.embeddings import EMBEDDING_SIZE, Embedder, get_embedder

needs_model = pytest.mark.skipif(
    not bge_m3.is_downloaded(get_settings().models_dir),
    reason="Модель не завантажено: uv run python -m app.integrations.download_model",
)


def closeness(first: list[float], second: list[float]) -> float:
    return sum(a * b for a, b in zip(first, second, strict=True))


@pytest.fixture
def embedder() -> Embedder:
    return get_embedder()


def test_missing_files_explain_what_to_do(tmp_path: Path) -> None:
    with pytest.raises(bge_m3.ModelNotDownloadedError, match="download_model"):
        bge_m3.load(tmp_path, threads=1)


def test_half_downloaded_model_is_not_ready(tmp_path: Path) -> None:
    folder = bge_m3.model_folder(tmp_path)
    for file in bge_m3.FILES[:-1]:
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        (folder / file).touch()

    assert not bge_m3.is_downloaded(tmp_path)


def test_library_does_not_send_statistics_about_our_use() -> None:
    # Бібліотека читає це під час імпорту, тому перевіряємо в новому процесі.
    code = "import os, app.integrations.bge_m3; print(os.environ['ORT_DISABLE_TELEMETRY'])"
    result = subprocess.run(  # noqa: S603  # запускаємо власний код із сталим текстом
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env={name: value for name, value in os.environ.items() if name != "ORT_DISABLE_TELEMETRY"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == "1"


@needs_model
@pytest.mark.parametrize(
    ("question", "similar", "different"),
    [
        (
            "Скільки коштує доставка?",
            "Відправлення Новою поштою — 80 грн",
            "Ми працюємо з 9 до 18 без вихідних",
        ),
        (
            "Як повернути гроші за покупку?",
            "Кошти за товар повертаємо протягом 14 днів",
            "Навушники бездротові, чорні, 30 годин роботи",
        ),
        (
            "Чи є щось для пробіжок під дощем?",
            "Водонепроникні кросівки для бігу",
            "Кавоварка крапельна на 10 чашок",
        ),
    ],
)
async def test_similar_ukrainian_phrases_are_closer(
    embedder: Embedder, question: str, similar: str, different: str
) -> None:
    question_vector = await embedder.embed_query(question)
    similar_vector, different_vector = await embedder.embed_documents([similar, different])

    assert closeness(question_vector, similar_vector) > closeness(question_vector, different_vector)


@needs_model
async def test_vector_has_the_expected_size_and_length(embedder: Embedder) -> None:
    vector = await embedder.embed_query("Чи є навушники до 2500 грн?")

    assert len(vector) == EMBEDDING_SIZE
    assert math.isclose(closeness(vector, vector), 1, abs_tol=1e-3)


@needs_model
async def test_too_long_text_is_cut_and_not_refused(embedder: Embedder) -> None:
    vector = await embedder.embed_query("доставка " * 5000)

    assert len(vector) == EMBEDDING_SIZE
