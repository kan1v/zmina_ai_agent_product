"""Поділ тексту на фрагменти. Пошук повертає саме їх, а не весь документ."""

import re
from collections.abc import Iterator

# В українському тексті це в середньому 370 токенів, а модель бере до 1024.
SIZE = 1200
# Кінець попереднього фрагмента повторюємо, щоб думка на межі не загубилася.
OVERLAP = 150

# Де ділити: спершу між абзацами, потім між реченнями й рядками, потім між словами.
SEPARATORS = (r"\n\n", r"(?<=[.!?…])\s|\n", r"\s")


def split_text(text: str) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in _pieces(text.strip(), SEPARATORS):
        if len(current) + len(piece) > SIZE:
            chunks.append(current.strip())
            current = _tail(current)
        current += piece
    chunks.append(current.strip())
    return [chunk for chunk in chunks if chunk]


def _pieces(text: str, separators: tuple[str, ...]) -> Iterator[str]:
    """Частини, кожна з яких разом із повтором уміститься у фрагмент."""
    longest = SIZE - OVERLAP
    if len(text) <= longest:
        yield text
    elif not separators:
        for start in range(0, len(text), longest):
            yield text[start : start + longest]
    else:
        start = 0
        for separator in re.finditer(separators[0], text):
            yield from _pieces(text[start : separator.end()], separators[1:])
            start = separator.end()
        yield from _pieces(text[start:], separators[1:])


def _tail(chunk: str) -> str:
    """Кінець фрагмента, який починається з нового речення, рядка або хоча б слова."""
    tail = chunk[-OVERLAP:]
    for separator in SEPARATORS[1:]:
        if found := re.search(separator, tail.rstrip()):
            return tail[found.end() :]
    return ""
