"""Читання прайсу з CSV. Без бази: на вході файл, на виході товари й помилки в рядках."""

import csv
import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import TypedDict

from app.core.text import decode_text, one_line

# Як колонку можуть назвати. Перша назва — та, яку показуємо людині.
COLUMNS = {
    "sku": ("артикул", "код", "код товару", "sku"),
    "name": ("назва", "назва товару", "товар", "найменування", "name"),
    "price": ("ціна", "вартість", "price"),
    "category": ("категорія", "category"),
    "description": ("опис", "description"),
    "in_stock": ("наявність", "в наявності", "залишок", "кількість", "availability", "stock"),
}
REQUIRED = ("sku", "name", "price")
DELIMITERS = ";,\t"
MAX_COLUMNS = 100

YES = {"так", "є", "в наявності", "є в наявності", "+", "yes", "true"}
NO = {"ні", "немає", "нема", "немає в наявності", "відсутній", "-", "no", "false"}

CURRENCY = re.compile(r"\s*(₴|грн\.?|uah)$", re.IGNORECASE)
# Розряди можуть бути розділені пробілом, комою або крапкою. Копійки — одна чи дві цифри,
# тому в «1,890» незрозуміло, що це: 1890 чи 1,89. Такої ціни не вгадуємо.
PRICE = re.compile(
    r"([0-9]+|[0-9]{1,3}(?: [0-9]{3})+"
    r"|[0-9]{1,3}(?:,[0-9]{3})+(?=\.)|[0-9]{1,3}(?:\.[0-9]{3})+(?=,))"
    r"(?:[.,]([0-9]{1,2}))?"
)
MAX_PRICE = Decimal("9999999999.99")
# Довгий числовий код Excel без попиту перетворює на 1,23E+11, і справжній уже не відновити.
SPOILED_BY_EXCEL = re.compile(r"[0-9]([.,][0-9]+)?E\+[0-9]+", re.IGNORECASE)


class PriceListError(Exception):
    """Файл не можна прочитати взагалі. Текст бачить людина."""


class ProductFields(TypedDict, total=False):
    """Поля товару з файлу. Якщо колонки немає, немає й поля: його не змінюємо."""

    name: str
    category: str
    description: str
    price: Decimal | None
    in_stock: bool


@dataclass(frozen=True)
class Row:
    line: int
    sku: str
    fields: ProductFields


@dataclass(frozen=True)
class RowError:
    line: int
    message: str


@dataclass(frozen=True)
class PriceList:
    rows: list[Row]
    errors: list[RowError]


def read_price_list(content: bytes, *, max_rows: int) -> PriceList:
    text = decode_text(content)
    if text is None:
        raise PriceListError("Це не CSV. В Excel виберіть «Зберегти як» → CSV UTF-8")
    # Excel сам додає такий рядок і сам його ховає.
    text = re.sub(r"\A\s*sep=.\r?\n", "", text)

    header_line, columns, lines = _find_header(text)
    rows: list[Row] = []
    errors: list[RowError] = []
    seen: dict[str, int] = {}
    for line, cells in lines:
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) + len(errors) >= max_rows:
            raise PriceListError(f"У файлі більше ніж {max_rows} товарів")
        try:
            row = _read_row(line, cells, columns)
            if row.sku in seen:
                raise ValueError(f"Артикул уже є в рядку {seen[row.sku]}")
        except ValueError as error:
            errors.append(RowError(line, str(error)))
        else:
            seen[row.sku] = line
            rows.append(row)
    if not rows and not errors:
        raise PriceListError(f"У файлі немає товарів: після рядка {header_line} він порожній")
    return PriceList(rows, errors)


type Lines = Iterator[tuple[int, list[str]]]


def _find_header(text: str) -> tuple[int, list[str | None], Lines]:
    """Номер рядка із заголовком, поле кожної колонки й решта рядків."""
    missing = list(REQUIRED)
    broken: PriceListError | None = None
    widest = 1
    for delimiter in DELIMITERS:
        lines = _lines(text, delimiter)
        try:
            found = next((item for item in lines if any(map(str.strip, item[1]))), None)
        except PriceListError as error:
            broken = error  # лапки не сходяться, можливо, бо розділювач не той
            continue
        if found is None:
            raise PriceListError("Файл порожній")
        line, header = found
        if len(header) > MAX_COLUMNS:
            raise PriceListError(f"У файлі більше ніж {MAX_COLUMNS} колонок")
        widest = max(widest, len(header))
        columns = [_field_of(title) for title in header]
        absent = [field for field in REQUIRED if field not in columns]
        if not absent:
            for field in COLUMNS:
                if columns.count(field) > 1:
                    raise PriceListError(f"Колонка «{COLUMNS[field][0]}» є у файлі двічі")
            return line, columns, lines
        missing = min(missing, absent, key=len)
    # Жоден розділювач не поділив рядок на колонки, тож річ саме в лапках.
    if broken and widest == 1:
        raise broken
    names = ", ".join(COLUMNS[field][0] for field in missing)
    raise PriceListError(f"У першому рядку не знайшли колонок: {names}")


def _lines(text: str, delimiter: str) -> Lines:
    """Рядки з номерами, як в Excel: клітинка з переносами — це один рядок."""
    # strict: інакше одна незакрита лапка мовчки «з'їла» б усі наступні товари.
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    line = 0
    try:
        for line, cells in enumerate(reader, start=1):
            yield line, cells
    except csv.Error:
        message = f"Не вдалося прочитати файл біля рядка {line + 1}. Перевірте лапки"
        raise PriceListError(message) from None


def _field_of(title: str) -> str | None:
    # «Ціна, грн» і «Ціна (₴)» — та сама колонка.
    name = re.split(r"[,(]", one_line(title).lower())[0].strip()
    return next((field for field, names in COLUMNS.items() if name in names), None)


def _read_row(line: int, cells: list[str], columns: list[str | None]) -> Row:
    # Зайва кома в ціні зсунула б усі наступні колонки.
    if len(cells) < len(columns) or any(cell.strip() for cell in cells[len(columns) :]):
        raise ValueError("Кількість колонок не така, як у заголовку. Перевірте коми й лапки")
    values = {field: one_line(cell) for field, cell in zip(columns, cells, strict=False) if field}

    sku = _text(values["sku"], "Артикул довший", 100)
    if not sku:
        raise ValueError("Не вказано артикул")
    if SPOILED_BY_EXCEL.fullmatch(sku):
        raise ValueError("Excel зіпсував артикул. Задайте колонці текстовий формат")
    name = _text(values["name"], "Назва довша", 300)
    if not name:
        raise ValueError("Не вказано назву")

    fields = ProductFields(name=name, price=parse_price(values["price"]))
    if "category" in values:
        fields["category"] = _text(values["category"], "Категорія довша", 120)
    if "description" in values:
        fields["description"] = _text(values["description"], "Опис довший", 2000)
    if "in_stock" in values:
        fields["in_stock"] = _parse_availability(values["in_stock"])
    return Row(line, sku, fields)


def _text(value: str, too_long: str, limit: int) -> str:
    if len(value) > limit:
        raise ValueError(f"{too_long} за {limit} символів")
    return value


def parse_price(text: str) -> Decimal | None:
    """Ціна в гривнях до копійки. None, якщо її не вказано."""
    text = one_line(text)
    if not text:
        return None
    found = PRICE.fullmatch(CURRENCY.sub("", text)) if len(text) <= 30 else None
    if found is None:
        raise ValueError(f"Незрозуміла ціна «{text[:30]}». Напишіть, наприклад, 1890,00")
    price = Decimal(f"{re.sub('[ .,]', '', found[1])}.{found[2] or 0}")
    if price > MAX_PRICE:
        raise ValueError("Завелика ціна")
    return price


def _parse_availability(text: str) -> bool:
    value = text.lower()
    if not value:
        raise ValueError("Не вказано наявність")
    if value in YES or value in NO:
        return value in YES
    if re.fullmatch(r"[0-9]{1,9}", value):  # кількість на складі
        return int(value) > 0
    raise ValueError(f"Незрозуміла наявність «{text[:30]}». Напишіть «так» або «ні»")
