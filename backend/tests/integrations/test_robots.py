import time

import pytest

from app.integrations.robots import Robots

SHOP = """
# Магазин
User-agent: Googlebot
Disallow: /

User-agent: *
Disallow: /cart
Disallow: /*?sort=
Disallow: /*.pdf$
Disallow: /admin/
Allow: /admin/dopomoha
Disallow:
Disallow: /кошик

Sitemap: https://navushnyk.ua/sitemap.xml
"""


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/", True),
        ("/dostavka", True),
        ("/cart", False),
        ("/cart/2", False),
        ("/navushnyky?sort=price", False),
        ("/navushnyky?page=2", True),
        ("/umovy.pdf", False),
        ("/umovy.pdf?v=2", True),
        ("/admin/users", False),
        ("/admin/dopomoha", True),
        ("/%D0%BA%D0%BE%D1%88%D0%B8%D0%BA", False),
    ],
)
def test_rules_of_a_usual_shop(path: str, allowed: bool) -> None:
    assert Robots(SHOP).allows(f"https://navushnyk.ua{path}") is allowed


def test_rules_for_us_replace_the_common_ones() -> None:
    robots = Robots(
        "User-agent: *\nDisallow: /\n\nUser-agent: other\nUser-agent: SiteReader\nDisallow: /a\n"
    )

    assert robots.allows("https://navushnyk.ua/b")
    assert not robots.allows("https://navushnyk.ua/a")


def test_equal_rules_allow() -> None:
    robots = Robots("User-agent: *\nDisallow: /a\nAllow: /a")

    assert robots.allows("https://navushnyk.ua/a")


@pytest.mark.parametrize("text", ["", "Disallow: /", "<html>Не знайдено</html>", "User-agent: *"])
def test_everything_is_allowed_without_rules(text: str) -> None:
    assert Robots(text).allows("https://navushnyk.ua/a")


@pytest.mark.parametrize(
    "text",
    [
        "User-agent: *\n" + ("Disallow: /" + "*a" * 100 + "b\n") * 2400,
        "User-agent: *\n" + "Disallow:/a\n" * 40_000,
        "User-agent: *\n" * 2000 + "Disallow:/a\n" * 2000,
        "User-agent: *\nDisallow: /a\n" * 18_000,
    ],
    ids=["багато зірочок", "багато правил", "багато повторів імені", "багато груп"],
)
def test_harmful_rules_do_not_stop_the_worker(text: str) -> None:
    started = time.perf_counter()
    robots = Robots(text)
    for _ in range(200):
        robots.allows("https://navushnyk.ua/" + "a" * 1900)
    assert time.perf_counter() - started < 0.6
