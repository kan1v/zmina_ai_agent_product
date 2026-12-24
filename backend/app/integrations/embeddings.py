"""Вектори: числа, які описують зміст тексту. Близькі вектори — схожі за змістом тексти."""

import asyncio
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, partial
from typing import Protocol

from app.core.config import get_settings
from app.integrations import bge_m3

EMBEDDING_SIZE = 1024
THREADS = get_settings().embedding_threads

# Рахує вектор одного тексту.
type Compute = Callable[[str], list[float]]


class Embedder(Protocol):
    """Те, що решта коду знає про модель векторів."""

    # Назва з версією. Зберігаємо поруч із вектором: вектори різних моделей не порівнюють.
    model: str

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Вектори текстів бізнесу, у тому самому порядку."""

    async def embed_query(self, text: str) -> list[float]:
        """Вектор запитання клієнта. Окремо, бо деякі моделі рахують його інакше."""


class QueuedEmbedder:
    """Одна модель на весь процес: завантажується за першої потреби, тексти йдуть по черзі.

    Рахуємо по одному тексту. На процесорі порції часу не заощаджують, а запитання клієнта
    чекало б на всю порцію.
    """

    def __init__(self, model: str, load: Callable[[], Compute]) -> None:
        self.model = model
        self._load = load
        self._compute: Compute | None = None
        # Один потік і є чергою: навіть якщо завдання скасували, два тексти не рахуються разом.
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="embeddings")

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        # Наступний текст стає в чергу лише після цього. Тому запитання не чекає весь каталог.
        return [await self.embed_query(text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        return await asyncio.get_running_loop().run_in_executor(self._thread, self._run, text)

    def _run(self, text: str) -> list[float]:
        if self._compute is None:
            self._compute = self._load()
        return self._compute(text)


@lru_cache
def get_embedder() -> Embedder:
    load = partial(bge_m3.load, get_settings().models_dir, threads=THREADS)
    return QueuedEmbedder(bge_m3.NAME, load)
