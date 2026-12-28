from contextlib import suppress
from decimal import Decimal
from time import perf_counter

import pytest

from app.modules.catalog.price_list import PriceListError, Row, parse_price, read_price_list

HEADER = "Артикул;Назва;Категорія;Опис;Ціна;Наявність\n"
EXCEL = HEADER + "NB-1;Навушники Їжак;Аудіо;Бездротові;1 890,00;так\n"
ROW = Row(
    line=2,
    sku="NB-1",
    fields={
        "name": "Навушники Їжак",
        "category": "Аудіо",
        "description": "Бездротові",
        "price": Decimal("1890.00"),
        "in_stock": True,
    },
)


def read(text: str, max_rows: int = 100) -> tuple[list[Row], list[tuple[int, str]]]:
    price_list = read_price_list(text.encode(), max_rows=max_rows)
    return price_list.rows, [(error.line, error.message) for error in price_list.errors]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1251"])
def test_file_saved_by_excel_is_read(encoding: str) -> None:
    price_list = read_price_list(EXCEL.encode(encoding), max_rows=100)

    assert (price_list.rows, price_list.errors) == ([ROW], [])


@pytest.mark.parametrize(
    "text",
    [
        EXCEL.replace("\n", "\r\n"),
        EXCEL.replace(";", "\t"),
        "Артикул,Назва,Категорія,Опис,Ціна,Наявність\n"
        'NB-1,Навушники Їжак,Аудіо,Бездротові,"1 890,00",так',
        # Кожна клітинка в лапках: так зберігають деякі програми.
        '"Артикул","Назва","Категорія","Опис","Ціна","Наявність"\n'
        '"NB-1","Навушники Їжак","Аудіо","Бездротові","1890.00","так"\n',
        "  АРТИКУЛ ;назва;Категорія;ОПИС;Ціна, грн;наявність;Примітка\n"
        "NB-1;Навушники Їжак;Аудіо;Бездротові;1890;є;своє\n",
        "sku;name;category;description;price;availability\n"
        "NB-1;Навушники Їжак;Аудіо;Бездротові;1890.00 грн;yes\n",
        EXCEL + ";;;;;\n\n",
    ],
)
def test_usual_variants_mean_the_same(text: str) -> None:
    assert read(text) == ([ROW], [])


def test_line_numbers_are_the_same_as_in_excel() -> None:
    text = "sep=;\n" + HEADER + 'A;Чохол;;"Два\nрядки";100;так\n\nB;;;;100;так\nC;Кабель;;;50;так\n'

    rows, errors = read(text)

    assert [(row.line, row.sku) for row in rows] == [(2, "A"), (5, "C")]
    assert rows[0].fields["description"] == "Два рядки"
    assert errors == [(4, "Не вказано назву")]


def test_missing_columns_are_not_touched() -> None:
    rows, _ = read("Артикул;Назва;Ціна\nA;Чохол;100\n")

    assert rows[0].fields == {"name": "Чохол", "price": Decimal("100")}


@pytest.mark.parametrize(
    ("line", "message"),
    [
        (";Чохол;;;100;так", "Не вказано артикул"),
        ("1,23E+11;Чохол;;;100;так", "Excel зіпсував артикул"),
        ("A;Чохол;;;багато;так", "Незрозуміла ціна"),
        ("A;Чохол;;;100;можливо", "Незрозуміла наявність"),
        ("A;Чохол;;;100;", "Не вказано наявність"),
        ("A;Чохол;;;1890;00;так", "колонок"),
        ("A;Чохол;;100", "колонок"),
        (f"{'A' * 101};Чохол;;;100;так", "Артикул довший за 100"),
        (f"A;{'Ч' * 301};;;100;так", "Назва довша за 300"),
        (f"A;Чохол;{'к' * 121};;100;так", "Категорія довша за 120"),
        (f"A;Чохол;;{'о' * 2001};100;так", "Опис довший за 2000"),
    ],
)
def test_bad_row_is_explained_and_the_rest_is_kept(line: str, message: str) -> None:
    rows, errors = read(f"{HEADER}{line}\nB;Кабель;;;50;ні\n")

    assert [row.sku for row in rows] == ["B"]
    [(number, text)] = errors
    assert number == 2 and message in text


def test_second_row_with_the_same_sku_is_an_error() -> None:
    rows, errors = read("Артикул;Назва;Ціна\nA;Чохол;100\nA;Чохол;200\n")

    assert [row.fields["price"] for row in rows] == [Decimal("100")]
    assert errors == [(3, "Артикул уже є в рядку 2")]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "порожній"),
        (b";;;\n", "порожній"),
        (b"\x00\x01\x02", "CSV"),
        (b"PK\x03\x04\x00\x00", "CSV"),
        ("Артикул;Назва\nA;Чохол\n".encode(), "ціна"),
        ("Привіт".encode(), "артикул, назва, ціна"),
        ("Артикул;Назва;Ціна;Вартість\nA;Чохол;1;2\n".encode(), "двічі"),
        (HEADER.encode(), "немає товарів"),
        ('"Артикул;Назва;Ціна\nA;Чохол;1\n'.encode(), "лапки"),
        ('Артикул;Назва;"Ціна\nA;Чохол;1\n'.encode(), "лапки"),
        ('"Артикул","Ціна"\n"A","1"\n'.encode(), "назва"),
        ('"Товари","Вартість, грн"\n"A","1"\n'.encode(), "артикул, назва"),
        (("Артикул;Назва;Ціна" + ";" * 98).encode(), "більше ніж 100 колонок"),
        (("Артикул,Назва,Ціна" + "," * 10_000_000).encode(), "більше ніж 100 колонок"),
        (("Артикул;Назва;Ціна\n" + "A;Чохол;1\n" * 101).encode(), "більше ніж 100"),
        (("Артикул;Назва;Ціна\nA;" + "а" * 200_000 + ";1\n").encode(), "рядка 2"),
        # Незакрита лапка «з'їла» б усі наступні товари.
        (b'sku;name;price;description\nA;B;1;"opys\nC;D;2;opys\n', "рядка 2"),
    ],
)
def test_unusable_file_is_refused_with_a_reason(content: bytes, message: str) -> None:
    with pytest.raises(PriceListError) as error:
        read_price_list(content, max_rows=100)

    assert message in str(error.value)


@pytest.mark.parametrize(
    ("text", "price"),
    [
        ("1890", "1890"),
        ("1890,5", "1890.5"),
        ("1890.50", "1890.50"),
        ("1 890,00", "1890.00"),
        ("1\u00a0890,00", "1890.00"),
        ("1\u202f890 ₴", "1890"),
        ("1 890,00 грн.", "1890.00"),
        ("1,890.00", "1890.00"),
        ("1.890,00", "1890.00"),
        ("1 234 567,89", "1234567.89"),
        ("0", "0"),
        ("0,01 UAH", "0.01"),
    ],
)
def test_price_is_kept_to_the_kopeck(text: str, price: str) -> None:
    assert parse_price(text) == Decimal(price)


def test_empty_price_means_it_is_unknown() -> None:
    assert parse_price("  ") is None


@pytest.mark.parametrize(
    "text",
    [
        "1,890",  # 1890 чи 1,89?
        "1.890",
        "1,890,000",
        "-5",
        "10$",
        "10 USD",
        "€10",
        "1E+05",
        "18 90",
        "1,2,3",
        "1890,",
        "від 100",
        "100-200",
        "٣",
        "12345678901",
        "1" * 100_000,
        "nan",
    ],
)
def test_unclear_price_is_not_guessed(text: str) -> None:
    with pytest.raises(ValueError, match="ціна"):
        parse_price(text)


@pytest.mark.parametrize(
    ("answers", "in_stock"),
    [
        (["Так", "в наявності", "+", "12", "Є", "yes"], True),
        (["ні", "Немає в наявності", "-", "0", "no"], False),
    ],
)
def test_availability_is_understood(answers: list[str], in_stock: bool) -> None:
    lines = [f"A{number};Чохол;1;{answer}" for number, answer in enumerate(answers)]

    rows, errors = read("Артикул;Назва;Ціна;Наявність\n" + "\n".join(lines))

    assert errors == []
    assert {row.fields["in_stock"] for row in rows} == {in_stock}


@pytest.mark.parametrize("piece", ["\n", ";", '"', "a;b;1\n", '";', "1 "])
def test_strange_file_does_not_hang(piece: str) -> None:
    content = ("Артикул;Назва;Ціна\n" + piece * (10_000_000 // len(piece))).encode()
    started = perf_counter()

    with suppress(PriceListError):
        assert read_price_list(content, max_rows=5000).rows == []

    assert perf_counter() - started < 3
