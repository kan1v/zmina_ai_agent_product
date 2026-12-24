"""Справжні файли для тестів. Створюємо їх у коді, щоб було видно, що всередині."""

import io
import zipfile

import docx
from docx.oxml import parse_xml
from pypdf import PdfWriter

WORD_NAMESPACES = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)


def pdf(*lines: str) -> bytes:
    """Мінімальний PDF з українським текстом: коди символів — UTF-16, як у більшості програм."""
    drawn = " T* ".join(f"<{line.encode('utf-16-be').hex()}> Tj" for line in lines)
    codes = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        "2 beginbfrange <0020> <007E> <0020> <0400> <04FF> <0400> endbfrange\n"
        "endcmap end end"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R"
        " /Resources << /Font << /F1 5 0 R >> >> >>",
        _stream(f"BT /F1 12 Tf 14 TL 50 700 Td {drawn} ET"),
        "<< /Type /Font /Subtype /Type0 /BaseFont /Golos /Encoding /Identity-H"
        " /DescendantFonts [6 0 R] /ToUnicode 7 0 R >>",
        "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Golos /DW 600"
        " /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>",
        _stream(codes),
    ]
    body, offsets = "%PDF-1.7\n", []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    size = len(objects) + 1
    return (
        f"{body}xref\n0 {size}\n0000000000 65535 f \n{table}"
        f"trailer << /Size {size} /Root 1 0 R >>\nstartxref\n{len(body)}\n%%EOF"
    ).encode("ascii")


def _stream(content: str) -> str:
    return f"<< /Length {len(content)} >>\nstream\n{content}\nendstream"


def scan(*, password: str | None = None, owner: str = "власник") -> bytes:
    """PDF без тексту, за потреби із паролем."""
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    if password is not None:
        writer.encrypt(password, owner, algorithm="AES-256")
    return _bytes(writer)


def locked_for_editing(content: bytes) -> bytes:
    """Пароль потрібен лише для змін, читати можна всім."""
    writer = PdfWriter(clone_from=io.BytesIO(content))
    writer.encrypt("", "власник", algorithm="AES-256")
    return _bytes(writer)


def _bytes(writer: PdfWriter) -> bytes:
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def word(*paragraphs: str, table: list[list[str]] | None = None, after: str = "") -> bytes:
    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table:
        rows = document.add_table(rows=len(table), cols=len(table[0])).rows
        for row, values in zip(rows, table, strict=True):
            for cell, value in zip(row.cells, values, strict=True):
                cell.text = value
    if after:
        document.add_paragraph(after)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def archive(name: str, *, megabytes: int = 0) -> bytes:
    """Архів з одним файлом із нулів: стискається в тисячу разів."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as file, file.open(name, "w") as entry:
        for _ in range(megabytes):
            entry.write(bytes(1024 * 1024))
    return buffer.getvalue()


def word_xml(body: str) -> bytes:
    """DOCX із розміткою, якої python-docx сама не створює: правки, поля шаблонів, написи."""
    document = docx.Document()
    markup = parse_xml(f"<w:body {WORD_NAMESPACES}>{body}</w:body>")
    for number, element in enumerate(list(markup)):
        document.element.body.insert(number, element)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def with_false_size(archive: bytes) -> bytes:
    """Архів, який обіцяє розгорнутися в тисячу байтів, а насправді значно більший."""
    size = archive.rfind(b"PK\x01\x02") + 24
    return archive[:size] + (1000).to_bytes(4, "little") + archive[size + 4 :]


# Так починаються всі старі файли Office. Зашифрований DOCX теж лежить у такій обгортці.
OLD_OFFICE = bytes.fromhex("d0cf11e0a1b11ae1") + bytes(600)
LOCKED_WORD = OLD_OFFICE + "EncryptedPackage".encode("utf-16-le") + bytes(100)
JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffdb0043") + bytes(range(256)) * 4
