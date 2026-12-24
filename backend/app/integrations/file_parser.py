"""Розбір PDF, DOCX і TXT. Це окремий процес, його запускає text_extraction.

Отримує файл на вхід, віддає текст. Налаштувань і бази не бачить.
"""

import codecs
import io
import re
import resource
import sys
import traceback
import unicodedata
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path

import docx
from docx.oxml.ns import qn
from docx.oxml.xmlchemy import BaseOxmlElement
from pypdf import PdfReader
from pypdf.errors import FileNotDecryptedError

from app.integrations.text_extraction import PROBLEM_EXIT_CODE, ExtractionError, Problem

# Великий DOCX займає в розгорнутому вигляді кілька десятків мегабайтів.
MAX_UNPACKED_BYTES = 100 * 1024 * 1024
OLD_OFFICE = bytes.fromhex("d0cf11e0a1b11ae1")
# У звичайному тексті таких символів немає, а в картинках і програмах є завжди.
BINARY = re.compile(r"[\x00-\x08\x0e-\x1f]")

# Розмітка DOCX.
PARAGRAPH, TABLE, TEXT = qn("w:p"), qn("w:tbl"), qn("w:t")
SYMBOLS = {qn("w:tab"): "\t", qn("w:br"): "\n", qn("w:cr"): "\n", qn("w:noBreakHyphen"): "-"}
INVISIBLE = {
    qn("w:pPr"),  # оформлення абзацу
    qn("w:del"),  # видалене в режимі правок
    qn("w:moveFrom"),  # звідси текст перемістили
    # Копія того самого напису для старих версій Word.
    "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback",
}


def parse(content: bytes, max_chars: int) -> str:
    """Повертає чистий текст. Тип визначає за вмістом: назва файлу може бути будь-якою."""
    if b"%PDF-" in content[:1024]:
        parts = _pdf(content)
    elif content.startswith(b"PK\x03\x04"):
        parts = _docx(content)
    elif content.startswith(OLD_OFFICE):
        locked = "EncryptedPackage".encode("utf-16-le") in content
        raise ExtractionError(Problem.PASSWORD if locked else Problem.UNSUPPORTED)
    else:
        parts = _txt(content)

    text = clean("\n\n".join(_no_longer_than(max_chars, parts)))
    if not any(character.isalnum() for character in text):
        raise ExtractionError(Problem.NO_TEXT)
    return text


def clean(text: str) -> str:
    """Прибирає службові символи й зайві пробіли. Між абзацами лишає один порожній рядок."""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"\r\n?|[\f\v\x85\u2028\u2029]", "\n", text)
    # Категорії C: керівні, невидимі й ті, що перевертають текст. База деяких і не прийме.
    text = "".join(
        character
        for character in text
        if character in "\n\t" or not unicodedata.category(character).startswith("C")
    )
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _no_longer_than(max_chars: int, parts: Iterable[str]) -> Iterator[str]:
    total = 0
    for part in parts:
        total += len(part)
        if total > max_chars:
            raise ExtractionError(Problem.TOO_LONG)
        yield part


def _pdf(content: bytes) -> Iterator[str]:
    try:
        # Файл, захищений лише від змін, pypdf відкриває сама: пароль для читання порожній.
        for page in PdfReader(io.BytesIO(content)).pages:
            yield page.extract_text()
    except FileNotDecryptedError:
        raise ExtractionError(Problem.PASSWORD) from None


def _docx(content: bytes) -> Iterator[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        files = archive.infolist()
    # XLSX, PPTX і звичайні архіви починаються так само.
    if all(file.filename != "word/document.xml" for file in files):
        raise ExtractionError(Problem.UNSUPPORTED)
    if sum(file.file_size for file in files) > MAX_UNPACKED_BYTES:
        raise ExtractionError(Problem.TOO_HEAVY)

    for block in docx.Document(io.BytesIO(content)).element.body:
        yield _word_text(block)


def _word_text(element: BaseOxmlElement) -> str:
    """Увесь видимий текст. Сама python-docx пропускає правки, поля шаблонів і написи."""
    if element.tag in INVISIBLE:
        return ""
    if element.tag == TEXT:
        return element.text or ""
    if element.tag in SYMBOLS:
        return SYMBOLS[element.tag]
    if element.tag == TABLE:
        return f"\n\n{_table(element)}\n\n"
    inside = "".join(map(_word_text, element))
    return f"\n\n{inside}\n\n" if element.tag == PARAGRAPH else inside


def _table(table: BaseOxmlElement) -> str:
    """Рядок таблиці — рядок тексту. Клітинку, об'єднану з верхніми, повторюємо в кожному."""
    lines = []
    above: dict[int, str] = {}
    for row in _items(table, qn("w:tr")):
        deleted = row.find(f"{qn('w:trPr')}/{qn('w:del')}") is not None  # у режимі правок
        texts, column = [], 0
        for cell in _items(row, qn("w:tc")):
            text = " ".join(_word_text(cell).split())
            merged = cell.find(f"{qn('w:tcPr')}/{qn('w:vMerge')}")
            if merged is not None and merged.get(qn("w:val")) != "restart":
                text = above.get(column, "")
            else:
                above[column] = "" if deleted else text
            texts.append(text)
            span = cell.find(f"{qn('w:tcPr')}/{qn('w:gridSpan')}")
            column += 1 if span is None else int(span.get(qn("w:val")))
        if any(texts) and not deleted:
            lines.append(" | ".join(texts))
    return "\n".join(lines)


def _items(parent: BaseOxmlElement, tag: str) -> Iterator[BaseOxmlElement]:
    """Рядки таблиці або клітинки рядка. У шаблонах вони бувають загорнуті в поле."""
    for child in parent:
        if child.tag == tag:
            yield child
        elif child.tag in (qn("w:sdt"), qn("w:sdtContent")):
            yield from _items(child, tag)


def _txt(content: bytes) -> Iterator[str]:
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ["utf-16"]
    else:
        # Старі програми Windows зберігають українською саме в cp1251.
        encodings = ["utf-8-sig", "cp1251"]
    for encoding in encodings:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        if not BINARY.search(text):
            yield text
            return
    raise ExtractionError(Problem.UNSUPPORTED)


def _limit_resources(seconds: int, memory_mb: int) -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    if sys.platform == "linux":  # macOS такого обмеження не має
        memory = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))


def _place(error: Exception) -> str:
    """Де саме впало, для логу. Без тексту помилки: у ньому може бути шматок файлу."""
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} {Path(last.filename).name}:{last.lineno}"


def main() -> int:
    seconds, memory_mb, max_chars = map(int, sys.argv[1:])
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


if __name__ == "__main__":
    sys.exit(main())
