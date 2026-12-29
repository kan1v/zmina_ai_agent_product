"""Читання сторінок одного сайту: текст, посилання, правила robots.txt."""

import asyncio
import re
from dataclasses import dataclass
from enum import StrEnum
from types import TracebackType
from typing import Self
from urllib.parse import urljoin

from app.integrations.robots import Robots
from app.integrations.safe_http import Response, SafeClient, UnavailableError
from app.integrations.text_extraction import ExtractionError, Limits, extract_page
from app.integrations.web_address import is_same_site, normalize

MAX_REQUESTS_PER_PAGE = 6  # разом із переадресаціями
MAX_ROBOTS_BYTES = 500 * 1024  # стільки вимагає стандарт
HTML = ("text/html", "application/xhtml+xml")
CHARSET = re.compile(r"""charset\s*=\s*["']?([\w.:-]{1,40})""", re.IGNORECASE)


class PageProblem(StrEnum):
    UNAVAILABLE = "unavailable"
    MOVED = "moved"
    FORBIDDEN = "forbidden"


class PageError(Exception):
    """Сторінку прочитати не вдалося. Винен сайт, а не ми."""

    def __init__(self, problem: PageProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


@dataclass(frozen=True)
class PageLimits:
    seconds: int
    max_bytes: int
    parsing: Limits


@dataclass(frozen=True)
class Page:
    url: str  # після переадресацій
    text: str
    links: list[str]
    size: int


class Website:
    """Правила сайту дізнається один раз, тому для кількох сторінок поспіль беріть один об'єкт."""

    def __init__(self, limits: PageLimits) -> None:
        self._limits = limits
        self._client = SafeClient()
        self._robots: dict[str, Robots] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        await self._client.__aexit__(error_type, error, trace)

    async def read(self, url: str) -> Page:
        try:
            async with asyncio.timeout(self._limits.seconds):
                url, response = await self._open(url)
        except (TimeoutError, UnavailableError):
            raise PageError(PageProblem.UNAVAILABLE) from None

        content_type = response.headers.get("content-type", "")
        encoding = response.headers.get("content-encoding", "identity")
        if (
            response.status != 200
            or not content_type.lower().startswith(HTML)
            or encoding != "identity"  # просили не стискати, але сайт стиснув
        ):
            raise PageError(PageProblem.UNAVAILABLE)

        charset = CHARSET.search(content_type)
        try:
            page = await extract_page(
                response.body,
                url=url,
                charset=charset[1] if charset else None,
                limits=self._limits.parsing,
            )
        except ExtractionError:
            raise PageError(PageProblem.UNAVAILABLE) from None
        robots = self._robots[urljoin(url, "/")]
        # В окремому потоці: посилань і правил може бути багато.
        links = await asyncio.to_thread(
            lambda: [link for link in page.links if robots.allows(link)]
        )
        return Page(url=url, text=page.text, links=links, size=len(response.body))

    async def _open(self, url: str) -> tuple[str, Response]:
        """Виконує переадресації в межах сайту. Повертає останню адресу й відповідь."""
        for _ in range(MAX_REQUESTS_PER_PAGE):
            if not (await self._robots_for(url)).allows(url):
                raise PageError(PageProblem.FORBIDDEN)
            response = await self._client.get(url, self._limits.max_bytes)
            target = _redirect(url, response)
            if target is None:
                return url, response
            url = target
        raise UnavailableError

    async def _robots_for(self, url: str) -> Robots:
        origin = urljoin(url, "/")
        if origin not in self._robots:
            self._robots[origin] = await self._read_robots(urljoin(url, "/robots.txt"))
        return self._robots[origin]

    async def _read_robots(self, url: str) -> Robots:
        for _ in range(MAX_REQUESTS_PER_PAGE):
            response = await self._client.get(url, MAX_ROBOTS_BYTES)
            # Правила можуть лежати й на іншому сайті. Внутрішню адресу клієнт не відкриє.
            target = normalize(response.headers.get("location", ""), base=url)
            if not 300 <= response.status < 400 or target is None:
                break
            url = target
        # Правила є, але зараз ми їх не знаємо. Стандарт вимагає в такому разі не читати сайт.
        if response.status >= 500 or response.status == 429:
            raise UnavailableError
        return Robots(
            response.body.decode("utf-8-sig", "replace") if response.status == 200 else ""
        )


def _redirect(url: str, response: Response) -> str | None:
    """Куди сайт переадресовує. None, якщо не переадресовує."""
    location = response.headers.get("location")
    if not 300 <= response.status < 400 or not location:
        return None
    target = normalize(location, base=url)
    if target is None or not is_same_site(target, url):
        raise PageError(PageProblem.MOVED)
    return target
