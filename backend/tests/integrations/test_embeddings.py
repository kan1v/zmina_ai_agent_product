"""Як воркер ділить одну модель між завданнями. Сама модель тут підмінена."""

import asyncio
import subprocess
import sys
import threading
import time

from app.core.config import BACKEND_DIR
from app.integrations.embeddings import QueuedEmbedder


class FakeModel:
    """Замість змісту повертає довжину тексту й запам'ятовує, як її викликали."""

    def __init__(self) -> None:
        self.loads = 0
        self.texts: list[str] = []
        self.running = 0
        self.max_running = 0
        self.threads: set[int] = set()
        self.started = threading.Event()

    def load(self) -> "FakeModel":
        self.loads += 1
        return self

    def __call__(self, text: str) -> list[float]:
        self.running += 1
        self.max_running = max(self.max_running, self.running)
        self.threads.add(threading.get_ident())
        self.texts.append(text)
        self.started.set()
        time.sleep(0.02)
        self.running -= 1
        return [float(len(text))]


def make_embedder() -> tuple[QueuedEmbedder, FakeModel]:
    model = FakeModel()
    return QueuedEmbedder("test-model", model.load), model


async def test_vectors_keep_the_order_of_texts() -> None:
    embedder, _ = make_embedder()

    assert await embedder.embed_documents(["ааа", "а", "аа"]) == [[3.0], [1.0], [2.0]]


async def test_empty_list_does_not_load_the_model() -> None:
    embedder, model = make_embedder()

    assert await embedder.embed_documents([]) == []
    assert model.loads == 0


async def test_parallel_tasks_share_one_model_and_take_turns() -> None:
    embedder, model = make_embedder()

    vectors = await asyncio.gather(*(embedder.embed_query("а" * n) for n in range(1, 6)))

    assert vectors == [[1.0], [2.0], [3.0], [4.0], [5.0]]
    assert model.loads == 1
    assert model.max_running == 1


async def test_model_works_outside_the_event_loop_thread() -> None:
    embedder, model = make_embedder()

    await embedder.embed_query("Скільки коштує доставка?")

    assert threading.get_ident() not in model.threads


async def test_question_does_not_wait_for_the_whole_catalog() -> None:
    embedder, model = make_embedder()
    catalog = asyncio.create_task(embedder.embed_documents(["товар"] * 10))
    await asyncio.to_thread(model.started.wait)

    await embedder.embed_query("запитання")

    # Перед запитанням пройшов поточний товар, щонайбільше ще один, а не весь каталог.
    assert model.texts.index("запитання") <= 2
    await catalog
    assert len(model.texts) == 11


async def test_cancelled_task_does_not_start_a_second_model() -> None:
    embedder, model = make_embedder()
    catalog = asyncio.create_task(embedder.embed_documents(["товар"]))
    await asyncio.to_thread(model.started.wait)

    # Потік зупинити не можна: він дорахує текст, хоч його вже ніхто не чекає.
    catalog.cancel()
    await embedder.embed_query("запитання")

    assert model.loads == 1
    assert model.max_running == 1


async def test_failed_load_is_tried_again() -> None:
    model = FakeModel()
    failures = [OSError("диск зайнятий")]

    def load() -> FakeModel:
        if failures:
            raise failures.pop()
        return model.load()

    embedder = QueuedEmbedder("test-model", load)
    first = await asyncio.gather(embedder.embed_query("раз"), return_exceptions=True)

    assert isinstance(first[0], OSError)
    assert await embedder.embed_query("раз") == [3.0]


def test_api_does_not_load_the_model_library() -> None:
    code = (
        "import sys, app.main, app.integrations.embeddings;"
        "print([m for m in ('onnxruntime', 'tokenizers', 'huggingface_hub') if m in sys.modules])"
    )
    result = subprocess.run(  # noqa: S603  # запускаємо власний код із сталим текстом
        [sys.executable, "-c", code], cwd=BACKEND_DIR, capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == "[]"
