"""Текст і посилання зі сторінки HTML. Це окремий процес, його запускає text_extraction."""

import codecs
import json
import re
import sys
from dataclasses import asdict
from urllib.parse import urlsplit

from lxml import etree

from app.core.text import clean_paragraphs
from app.integrations.parser_process import run
from app.integrations.text_extraction import PageText
from app.integrations.web_address import is_same_site, normalize

MAX_LINKS = 200

# Код, меню, кнопки та інше, що не є текстом сторінки.
SKIPPED = frozenset(
    "head script style noscript template svg math iframe object canvas audio video"
    " nav button select textarea".split()
)
PARAGRAPHS = frozenset(
    "p h1 h2 h3 h4 h5 h6 ul ol dl table section article main header footer aside form"
    " blockquote pre figure address details hr".split()
)
LINES = frozenset("div li dt dd tr br caption summary figcaption legend label".split())

FILE = re.compile(
    r"\.(jpe?g|png|gif|webp|svg|ico|css|js|json|xml|rss|pdf|docx?|xlsx?|pptx?|csv|txt|zip|rar|7z"
    r"|gz|mp[34]|avi|mov|webm|wav|apk|exe|woff2?)$",
    re.IGNORECASE,
)
META_CHARSET = re.compile(rb"""<meta[^>]{0,200}charset\s*=\s*["']?([\w.:-]{1,40})""", re.IGNORECASE)


def parse(content: bytes, max_chars: int, *, url: str, charset: str) -> PageText:
    html = _decode(content, charset)
    # Текст уже розкодовано, тому кодування, назване в самій сторінці, ролі не грає.
    parser = etree.HTMLParser(encoding="utf-8", remove_comments=True, remove_pis=True)
    try:
        root = etree.fromstring(html.encode(errors="replace"), parser)
    except etree.XMLSyntaxError:  # порожня сторінка
        root = None
    if root is None:
        return PageText(text="", links=[])
    text = _visible_text(root)
    # Сайт, який малюють скрипти, має лише заголовок. Для пошуку він порожній.
    if any(character.isalnum() for character in text):
        text = f"{root.findtext('head/title') or ''}\n\n{text}"
    else:
        text = ""
    return PageText(text=clean_paragraphs(text)[:max_chars].rstrip(), links=_links(root, url))


def _decode(content: bytes, charset: str) -> str:
    """Кодування з відповіді сайту, потім зі сторінки, а якщо його ніде немає, підбираємо."""
    in_page = META_CHARSET.search(content[:4096])
    for name in filter(None, (charset, in_page and in_page[1].decode(errors="replace"))):
        try:
            return content.decode(name, errors="replace")
        except (LookupError, UnicodeError):  # такого кодування немає
            continue
    try:
        # Сторінку могли обрізати посеред літери: неповний кінець цей спосіб пропускає.
        return codecs.getincrementaldecoder("utf-8")().decode(content)
    except UnicodeDecodeError:
        return content.decode("cp1251", errors="replace")


def _visible_text(root: etree._Element) -> str:
    text = _Text()
    walk = etree.iterwalk(root, events=("start", "end"))
    for event, element in walk:
        if event == "start":
            if element.tag in SKIPPED:
                walk.skip_subtree()
                continue
            if element.tag in ("td", "th"):
                text.start_cell(element)
            text.separate(element.tag)
            text.add(element.text)
        else:
            if element.tag not in SKIPPED:
                text.separate(element.tag)
                text.end_cell(element)
            text.add(element.tail)
    return "".join(text.parts)


class _Text:
    """Збирає текст. Кілька меж поспіль зливаються в одну, найбільшу."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self._separator = ""
        self._cell: etree._Element | None = None

    def separate(self, tag: str) -> None:
        separator = "\n\n" if tag in PARAGRAPHS else "\n" if tag in LINES else ""
        if separator and self._cell is not None:
            separator = " "
        self._separator = max(self._separator, separator, key=lambda one: (one.count("\n"), one))

    def add(self, text: str | None) -> None:
        text = re.sub(r"\s+", " ", text or "")
        if not text or (text == " " and self._separator):
            return
        self.parts += [self._separator, text]
        self._separator = ""

    def start_cell(self, cell: etree._Element) -> None:
        if cell.getprevious() is not None:
            self.add(" | ")
        # Рядок таблиці — рядок тексту. Якщо в клітинці ціла таблиця, це не таблиця,
        # а розмітка сторінки, і її не чіпаємо.
        if self._cell is None and cell.find(".//table") is None:
            self._cell = cell

    def end_cell(self, element: etree._Element) -> None:
        if element is self._cell:
            self._cell = None
            self._separator = ""


def _links(root: etree._Element, page_url: str) -> list[str]:
    page = urlsplit(page_url)
    base = root.find(".//base[@href]")
    start = page_url if base is None else normalize(base.get("href"), base=page_url) or page_url
    found = set()
    for link in root.iter("a"):
        address = normalize(link.get("href") or "", base=start)
        if address is None or "nofollow" in (link.get("rel") or "").lower():
            continue
        if not is_same_site(address, page_url) or FILE.search(urlsplit(address).path):
            continue
        # Частина посилань буває з http:// або без www. Без цього читали б сторінку двічі.
        found.add(urlsplit(address)._replace(scheme=page.scheme, netloc=page.netloc).geturl())
    return sorted(found - {page_url}, key=lambda url: (len(url), url))[:MAX_LINKS]


def main() -> int:
    url, charset = sys.argv[4:]

    def parse_to_json(content: bytes, max_chars: int) -> str:
        return json.dumps(asdict(parse(content, max_chars, url=url, charset=charset)))

    return run(parse_to_json)


if __name__ == "__main__":
    sys.exit(main())
