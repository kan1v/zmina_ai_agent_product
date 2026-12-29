"""Оболонка окремого процесу, який розбирає чужий файл або сторінку.

Процес отримує вміст на вхід і віддає текст. Налаштувань і бази не бачить.
"""

import resource
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from app.integrations.text_extraction import PROBLEM_EXIT_CODE, ExtractionError, Problem


def run(parse: Callable[[bytes, int], str]) -> int:
    """Перші три аргументи процесу — це Limits. parse отримує вміст і max_chars."""
    seconds, memory_mb, max_chars = map(int, sys.argv[1:4])
    _limit_resources(seconds, memory_mb)
    try:
        output, code = parse(sys.stdin.buffer.read(), max_chars), 0
    except ExtractionError as error:
        output, code = error.problem.value, PROBLEM_EXIT_CODE
    except MemoryError:
        output, code = Problem.TOO_HEAVY.value, PROBLEM_EXIT_CODE
    except Exception as error:  # бібліотеки падають на зіпсованих файлах по-різному
        output, code = f"{Problem.BROKEN.value}\n{_place(error)}", PROBLEM_EXIT_CODE
    sys.stdout.buffer.write(output.encode())
    return code


def _limit_resources(seconds: int, memory_mb: int) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    if sys.platform == "linux":  # macOS такого обмеження не має
        memory = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))


def _place(error: Exception) -> str:
    """Де саме впало, для логу. Без тексту помилки: у ньому може бути шматок файлу."""
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} {Path(last.filename).name}:{last.lineno}"
