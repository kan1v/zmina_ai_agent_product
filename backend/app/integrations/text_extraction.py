"""Текст із файлу або сторінки. Розбирає окремий процес: чужий вміст може зависнути
або з'їсти всю пам'ять.
"""

import asyncio
import ctypes
import json
import os
import sys
from dataclasses import astuple, dataclass
from enum import StrEnum

import structlog

from app.core.config import BACKEND_DIR

PARSER = (sys.executable, "-m", "app.integrations.file_parser")
PAGE_PARSER = (sys.executable, "-m", "app.integrations.page_parser")
# З таким кодом процес завершується, коли винен файл. Замість тексту пише причину,
# а другим рядком — місце помилки, якщо воно відоме.
PROBLEM_EXIT_CODE = 3

logger = structlog.get_logger()


class Problem(StrEnum):
    UNSUPPORTED = "unsupported"
    PASSWORD = "password"  # noqa: S105  # назва причини, а не пароль
    BROKEN = "broken"
    NO_TEXT = "no_text"
    TOO_LONG = "too_long"
    TOO_HEAVY = "too_heavy"


class ExtractionError(Exception):
    """Винен сам файл, тому повторювати немає сенсу."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.value)
        self.problem = problem


@dataclass(frozen=True)
class Limits:
    seconds: int
    memory_mb: int
    max_chars: int


@dataclass(frozen=True)
class PageText:
    text: str
    # Повні адреси сторінок того самого сайту, коротші першими.
    links: list[str]


async def extract_text(content: bytes, limits: Limits) -> str:
    return await _run(PARSER, content, limits)


async def extract_page(
    content: bytes, *, url: str, charset: str | None, limits: Limits
) -> PageText:
    """Сторінка HTML. Довший за max_chars текст обрізає. charset — кодування, яке назвав сайт."""
    return PageText(**json.loads(await _run(PAGE_PARSER, content, limits, url, charset or "")))


async def _run(parser: tuple[str, ...], content: bytes, limits: Limits, *details: str) -> str:
    _hide_our_process()
    process = await asyncio.create_subprocess_exec(
        *parser,
        *map(str, astuple(limits)),
        *details,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        # Туди бібліотеки пишуть зауваження про файл, іноді разом із його текстом.
        stderr=asyncio.subprocess.DEVNULL,
        cwd=BACKEND_DIR,
        # Навіть якщо файл зламає бібліотеку, паролів він не побачить.
        env={},
    )
    try:
        async with asyncio.timeout(limits.seconds):
            output, _ = await process.communicate(content)
    except TimeoutError:
        raise ExtractionError(Problem.TOO_HEAVY) from None
    finally:
        # Сюди потрапляємо й тоді, коли скасували саме завдання.
        if process.returncode is None:
            process.kill()
            await process.wait()

    if process.returncode == PROBLEM_EXIT_CODE:
        reason, _, detail = output.decode().partition("\n")
        problem = Problem(reason)
        # Якщо файл насправді цілий, а помилка наша, знайти її можна лише за цим рядком.
        logger.info("file_rejected", problem=problem.value, detail=detail[:200])
        raise ExtractionError(problem)
    # Від'ємний код: процес зупинила система, бо він перевищив ліміт, або впала бібліотека.
    if process.returncode is not None and process.returncode < 0:
        raise ExtractionError(Problem.TOO_HEAVY)
    if process.returncode != 0:
        raise RuntimeError(f"Розбір файлу не запустився, код {process.returncode}")
    return output.decode()


def _hide_our_process() -> None:
    """Забороняє іншим процесам читати нашу пам'ять і змінні середовища, де є пароль бази.

    У Linux це може кожен процес того самого користувача, тож і той, що розбирає чужий файл.
    """
    if sys.platform != "linux":
        return
    set_dumpable = 4  # PR_SET_DUMPABLE з <linux/prctl.h>
    if ctypes.CDLL(None, use_errno=True).prctl(set_dumpable, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
