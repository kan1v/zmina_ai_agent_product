"""Очищення тексту, який надіслали люди: файли, назви, таблиці."""

import codecs
import re
import unicodedata

# У звичайному тексті таких символів немає, а в картинках і програмах є завжди.
_BINARY = re.compile(r"[\x00-\x08\x0e-\x1f]")


def decode_text(content: bytes) -> str | None:
    """Текст файлу, який зберегли в будь-якій звичній програмі. None, якщо це не текст."""
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ["utf-16"]
    else:
        # Старі програми Windows і Excel зберігають українською саме в cp1251.
        encodings = ["utf-8-sig", "cp1251"]
    for encoding in encodings:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        if not _BINARY.search(text):
            return text
    return None


def remove_invisible(text: str) -> str:
    """Прибирає керівні символи й ті, що перевертають текст. Пробіли й переноси лишає.

    Деяких із них PostgreSQL узагалі не зберігає.
    """
    return "".join(
        character
        for character in text
        if character.isspace() or not unicodedata.category(character).startswith("C")
    )


def one_line(text: str) -> str:
    """Текст в один рядок, без зайвих пробілів і невидимих символів."""
    return " ".join(remove_invisible(unicodedata.normalize("NFC", text)).split())


def clean_paragraphs(text: str) -> str:
    """Прибирає службові символи й зайві пробіли. Між абзацами лишає один порожній рядок."""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"\r\n?|[\f\v\x85\u2028\u2029]", "\n", text)
    text = remove_invisible(text)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
