import asyncio
import sys

import pytest

from app.integrations import text_extraction
from app.integrations.text_extraction import Limits, PageText, extract_page
from app.integrations.website import Page, PageError, PageLimits, PageProblem, Website
from tests.integrations.internet import Internet, Reply, moved

SITE = "http://navushnyk.ua"
PARSING = Limits(seconds=30, memory_mb=512, max_chars=1000)
LIMITS = PageLimits(seconds=5, max_bytes=100_000, parsing=PARSING)


async def parse(
    html: str | bytes, charset: str | None = "utf-8", limits: Limits = PARSING
) -> PageText:
    content = html.encode() if isinstance(html, str) else html
    return await extract_page(content, url=f"{SITE}/dovidka/", charset=charset, limits=limits)


async def read(path: str = "/", limits: PageLimits = LIMITS) -> Page:
    async with Website(limits) as site:
        return await site.read(SITE + path)


async def problem(path: str = "/", limits: PageLimits = LIMITS) -> PageProblem:
    with pytest.raises(PageError) as error:
        await read(path, limits)
    return error.value.problem


async def test_visible_text_keeps_its_structure() -> None:
    page = await parse(
        """<!doctype html><html><head><title>Доставка — Навушник</title>
        <style>p{color:red}</style><script>var a = "<p>код</p>"</script></head>
        <body><nav><a href="/">Головна</a></nav><!-- коментар -->
        <h1>Доставка</h1><p>Новою <b>поштою</b>,
           80&nbsp;₴.<br>Щодня.</p>
        <ul><li>Київ</li><li>Львів</li></ul>
        <table><tr><th>Місто</th><th>Ціна</th></tr><tr><td>Одеса</td><td> 90 ₴ </td></tr></table>
        <noscript>Увімкніть JavaScript</noscript><template>шаблон</template>
        <button>Купити</button><select><option>1</option></select><textarea>чернетка</textarea>
        <div>Графік<div>9:00–18:00</div>без вихідних</div>
        </body></html>"""
    )

    assert page.text == (
        "Доставка — Навушник\n\nДоставка\n\nНовою поштою, 80 ₴.\nЩодня.\n\nКиїв\nЛьвів\n\n"
        "Місто | Ціна\nОдеса | 90 ₴\n\nГрафік\n9:00–18:00\nбез вихідних"
    )


@pytest.mark.parametrize(
    ("content", "charset"),
    [
        ("<p>Їжак ґаздує</p>".encode(), None),
        ("<p>Їжак ґаздує</p>".encode("cp1251"), None),
        ("<p>Їжак ґаздує</p>".encode("cp1251"), "windows-1251"),
        ('<meta charset="windows-1251"><p>Їжак ґаздує</p>'.encode("cp1251"), None),
        ('<meta charset="windows-1251"><p>Їжак ґаздує</p>'.encode(), "utf-8"),
        ("<p>Їжак ґаздує</p>".encode(), "вигадане"),
        ('<?xml version="1.0" encoding="utf-8"?><html><p>Їжак ґаздує</p></html>'.encode(), None),
    ],
)
async def test_text_is_read_whatever_the_encoding(content: bytes, charset: str | None) -> None:
    assert (await parse(content, charset)).text == "Їжак ґаздує"


async def test_only_links_to_pages_of_the_same_site_are_given() -> None:
    page = await parse(
        """<a href="oplata">1</a><a href="/kontakty#mapa">2</a><a href="/kontakty">3</a>
        <a href="https://www.navushnyk.ua/pro-nas">4</a><a href="https://facebook.com/x">5</a>
        <a href="tel:+380441234567">6</a><a href="/umovy.PDF">7</a><a href="/a.jpg?w=1">8</a>
        <a href="/cart" rel="noopener nofollow">9</a><a>10</a><a href="http://127.0.0.1/">11</a>"""
    )

    # Коротші першими. Сайт пишемо так, як у самої сторінки, щоб не читати її двічі.
    assert page.links == [f"{SITE}/pro-nas", f"{SITE}/kontakty", f"{SITE}/dovidka/oplata"]


async def test_base_of_the_page_is_respected() -> None:
    page = await parse('<base href="/ua/"><a href="oplata">1</a>')

    assert page.links == [f"{SITE}/ua/oplata"]


async def test_page_is_cut_and_does_not_fail() -> None:
    page = await parse("<p>" + "слово " * 1000, limits=Limits(30, 512, max_chars=100))

    assert len(page.text) <= 100
    assert page.text.startswith("слово слово")


@pytest.mark.parametrize(
    "html",
    ["", "   ", "<html></html>", "<title>Магазин</title><div id=root>...</div><script>a</script>"],
)
async def test_page_without_text_is_empty(html: str) -> None:
    assert await parse(html) == PageText(text="", links=[])


async def test_deeply_nested_page_is_read() -> None:
    assert (await parse("<div>" * 200 + "текст")).text == "текст"


async def test_absurdly_nested_page_does_not_break_parsing() -> None:
    page = await parse("<p>Початок</p>" + "<div>" * 100_000 + "текст")

    assert page.text.startswith("Початок")


async def test_page_is_read_from_the_site(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": '<h1>Навушник</h1><a href="/kontakty">Контакти</a>'})

    page = await read()

    assert page == Page(
        url=f"{SITE}/", text="Навушник\n\nКонтакти", links=[f"{SITE}/kontakty"], size=page.size
    )
    assert internet.requests == ["navushnyk.ua/robots.txt", "navushnyk.ua/"]


async def test_redirect_inside_the_site_is_followed(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": moved("http://www.navushnyk.ua/ua/")})
    internet.add("www.navushnyk.ua", {"/ua/": moved("home"), "/ua/home": "<p>Вітаємо</p>"})

    page = await read()

    assert (page.url, page.text) == ("http://www.navushnyk.ua/ua/home", "Вітаємо")


@pytest.mark.parametrize(
    "target",
    ["https://facebook.com/x", "http://127.0.0.1/", "http://db/", "http://navushnyk.ua:5432/"],
)
async def test_redirect_to_another_site_is_not_followed(internet: Internet, target: str) -> None:
    internet.add("navushnyk.ua", {"/": moved(target)})
    internet.add("db", {"/": "таємниця"}, ip="172.18.0.2")

    assert await problem() == PageProblem.MOVED
    assert len(internet.connections) == 1


async def test_redirect_to_an_internal_ip_of_the_same_site_is_not_followed(
    internet: Internet,
) -> None:
    internet.add("navushnyk.ua", {"/": moved("http://www.navushnyk.ua/")})
    internet.add("www.navushnyk.ua", {"/": "таємниця"}, ip="172.18.0.2")

    assert await problem() == PageProblem.UNAVAILABLE
    assert len(internet.connections) == 1


async def test_endless_redirects_are_stopped(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": moved("/")})

    assert await problem() == PageProblem.UNAVAILABLE
    assert len(internet.requests) < 10


@pytest.mark.parametrize(
    "reply",
    [
        Reply("<p>Немає</p>", status=404),
        Reply("<p>Перевірка</p>", status=403),
        Reply("<p>Збій</p>", status=500),
        Reply(status=302),
        Reply("%PDF-1.7", headers={"Content-Type": "application/pdf"}),
        Reply("<p>Стиснуто</p>", headers={"Content-Encoding": "gzip"}),
    ],
)
async def test_page_which_cannot_be_read(internet: Internet, reply: Reply) -> None:
    internet.add("navushnyk.ua", {"/": reply})

    assert await problem() == PageProblem.UNAVAILABLE


async def test_page_forbidden_by_robots_is_not_opened(internet: Internet) -> None:
    internet.add(
        "navushnyk.ua",
        {
            "/robots.txt": Reply("User-agent: *\nDisallow: /cart"),
            "/": '<a href="/cart">1</a><a href="/oplata">2</a>',
            "/a": moved("/cart"),
            "/cart": "Кошик",
        },
    )

    assert await problem("/cart") == PageProblem.FORBIDDEN
    assert await problem("/a") == PageProblem.FORBIDDEN
    assert (await read()).links == [f"{SITE}/oplata"]
    assert "navushnyk.ua/cart" not in internet.requests


async def test_robots_are_asked_once(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": "Перша", "/2": "Друга"})

    async with Website(LIMITS) as site:
        await site.read(f"{SITE}/")
        await site.read(f"{SITE}/2")

    assert internet.requests.count("navushnyk.ua/robots.txt") == 1


async def test_site_which_cannot_show_its_robots_is_not_read(internet: Internet) -> None:
    """Так вимагає стандарт: правила є, але зараз ми їх не знаємо."""
    internet.add("navushnyk.ua", {"/robots.txt": Reply(status=503), "/": "Вітаємо"})

    assert await problem() == PageProblem.UNAVAILABLE


async def test_robots_moved_to_another_site_still_work(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/robots.txt": moved("http://cdn.ua/r.txt"), "/": "Вітаємо"})
    internet.add("cdn.ua", {"/r.txt": "User-agent: *\nDisallow: /"})

    assert await problem() == PageProblem.FORBIDDEN


async def test_robots_moved_to_an_internal_address_are_not_opened(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/robots.txt": moved("http://evil.ua/"), "/": "Вітаємо"})
    internet.add("evil.ua", {"/": "таємниця"}, ip="172.18.0.2")

    assert await problem() == PageProblem.UNAVAILABLE
    assert internet.requests == ["navushnyk.ua/robots.txt"]


@pytest.mark.parametrize("target", ["/robots.txt", "http://127.0.0.1/"])
async def test_robots_which_lead_nowhere_forbid_nothing(internet: Internet, target: str) -> None:
    """Так каже стандарт: після п'яти переадресацій вважаємо, що правил немає."""
    internet.add("navushnyk.ua", {"/robots.txt": moved(target), "/": "Вітаємо"})

    assert (await read()).text == "Вітаємо"


async def test_robots_saved_by_windows_notepad_work(internet: Internet) -> None:
    robots = "User-agent: *\nDisallow: /".encode("utf-8-sig")
    internet.add("navushnyk.ua", {"/robots.txt": Reply(robots), "/": "Вітаємо"})

    assert await problem() == PageProblem.FORBIDDEN


async def test_slow_page_is_stopped(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": Reply("Вітаємо", delay=5)})
    limits = PageLimits(seconds=1, max_bytes=1000, parsing=PARSING)

    async with asyncio.timeout(3):
        assert await problem(limits=limits) == PageProblem.UNAVAILABLE


async def test_only_the_beginning_of_a_huge_page_is_used(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": "<p>Початок</p>" + " " * 200_000 + "<p>Кінець</p>"})

    page = await read()

    assert (page.text, page.size) == ("Початок", 100_000)


async def test_page_which_breaks_the_parser_is_skipped(
    internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    internet.add("navushnyk.ua", {"/": "Вітаємо"})
    code = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    monkeypatch.setattr(text_extraction, "PAGE_PARSER", (sys.executable, "-c", code))

    assert await problem() == PageProblem.UNAVAILABLE
