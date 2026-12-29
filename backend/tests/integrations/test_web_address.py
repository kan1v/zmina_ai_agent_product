import pytest

from app.integrations.web_address import is_same_site, normalize, parse_site_address


@pytest.mark.parametrize(
    ("typed", "address"),
    [
        ("navushnyk.ua", "https://navushnyk.ua/"),
        ("  HTTPS://Navushnyk.UA/Dostavka ", "https://navushnyk.ua/Dostavka"),
        ("http://navushnyk.ua:80", "http://navushnyk.ua/"),
        ("мій-магазин.укр/a b", "https://xn----8sbalvgbxcp0y.xn--j1amh/a%20b"),
        ("https://navushnyk.ua/a?b=1&c=ґ#top", "https://navushnyk.ua/a?b=1&c=%D2%91"),
    ],
)
def test_address_is_written_in_one_way(typed: str, address: str) -> None:
    assert parse_site_address(typed) == address


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "навушники",
        "localhost",
        "http://localhost:8000/dev",
        "http://127.0.0.1/",
        "http://127.1/",
        "http://2130706433/",
        "http://0x7f.0.0.0x1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "https://navushnyk.ua:5432/",
        "https://admin:secret@navushnyk.ua/",
        "https://navushnyk.ua@db/",
        "ftp://navushnyk.ua/",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://navushnyk..ua/",
        "https://navushnyk.ua:port/",
        "https://navushnyk.ua/" + "a" * 2000,
    ],
)
def test_bad_address_is_refused(typed: str) -> None:
    assert parse_site_address(typed) is None


@pytest.mark.parametrize(
    ("link", "address"),
    [
        ("/kontakty", "https://navushnyk.ua/kontakty"),
        ("oplata", "https://navushnyk.ua/dovidka/oplata"),
        ("../pro-nas#komanda", "https://navushnyk.ua/pro-nas"),
        ("//navushnyk.ua/a", "https://navushnyk.ua/a"),
        ("tel:+380441234567", None),
        ("mailto:olena@navushnyk.ua", None),
        ("http://[зламано", None),
    ],
)
def test_link_is_resolved_from_its_page(link: str, address: str | None) -> None:
    assert normalize(link, base="https://navushnyk.ua/dovidka/") == address


@pytest.mark.parametrize(
    ("other", "same"),
    [
        ("http://www.navushnyk.ua/a", True),
        ("https://navushnyk.ua/", True),
        ("https://blog.navushnyk.ua/", False),
        ("https://navushnyk.ua.evil.com/", False),
    ],
)
def test_same_site(other: str, same: bool) -> None:
    assert is_same_site("https://navushnyk.ua/", other) is same
