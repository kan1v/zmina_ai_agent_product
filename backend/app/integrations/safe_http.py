"""Запити до чужих сайтів. Внутрішні адреси відкрити неможливо.

Адресу сайту дає клієнт, тож він може вказати нашу базу або сусідній сервер (атака SSRF).
Перевіряти саму адресу мало: звичайна назва може вести на внутрішній IP, а DNS щоразу
відповідає інакше. Тому перевірка стоїть у місці з'єднання і з'єднуємося з тим самим IP,
який перевірили.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from types import TracebackType
from typing import Self

import httpcore

from app.integrations.web_address import DEFAULT_PORTS

NAME = "SiteReader"
HEADERS: dict[bytes | str, bytes | str] = {
    "User-Agent": f"Mozilla/5.0 (compatible; {NAME}/1.0)",
    "Accept": "text/html,text/plain;q=0.9",
    "Accept-Language": "uk",
    # Стиснуту відповідь довелося б розпаковувати, а вона може виявитися бомбою.
    "Accept-Encoding": "identity",
}
CONNECT_SECONDS = 5
NETWORK: httpcore.AsyncNetworkBackend = httpcore.AnyIOBackend()

# Лише звичайні адреси IPv6. В інших діапазонах буває схована адреса IPv4, зокрема внутрішня.
_USUAL_IPV6 = ipaddress.ip_network("2000::/3")


class UnavailableError(Exception):
    """Сайт не відповідає, або з'єднуватися з ним не можна. Різницю не показуємо:
    інакше через нас можна було б розвідувати внутрішню мережу.
    """


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    body: bytes


class SafeClient:
    """Клієнт для кількох запитів поспіль. Переадресацій не виконує, лише повідомляє про них.

    Загальний час запиту обмежує той, хто його викликає.
    """

    def __init__(self) -> None:
        self._pool = httpcore.AsyncConnectionPool(network_backend=_PublicNetwork())

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        await self._pool.aclose()

    async def get(self, url: str, max_bytes: int) -> Response:
        """Читає не більше max_bytes, решту відкидає."""
        body = bytearray()
        try:
            async with self._pool.stream(
                "GET", url, headers=HEADERS, extensions={"timeout": {"connect": CONNECT_SECONDS}}
            ) as response:
                async for part in response.aiter_stream():
                    body += part
                    if len(body) >= max_bytes:
                        break
        except (
            httpcore.NetworkError,
            httpcore.TimeoutException,
            httpcore.ProtocolError,
            httpcore.UnsupportedProtocol,
        ) as error:
            raise UnavailableError from error
        headers = {
            name.decode(errors="replace").lower(): value.decode(errors="replace")
            for name, value in response.headers
        }
        return Response(response.status, headers, bytes(body[:max_bytes]))


class _PublicNetwork(httpcore.AsyncNetworkBackend):
    """З'єднується лише з публічними IP. Назву сайту для TLS httpcore перевіряє сама."""

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109  # так вимагає httpcore
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if port not in DEFAULT_PORTS.values():
            raise UnavailableError
        try:
            addresses = await resolve(host, port)
        except (OSError, UnicodeError) as error:
            raise UnavailableError from error
        # Одна внутрішня адреса серед публічних — уже ознака атаки.
        if not addresses or not all(map(is_public, addresses)):
            raise UnavailableError

        for address in addresses:
            try:
                return await NETWORK.connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except (httpcore.NetworkError, httpcore.TimeoutException):
                continue  # наприклад, на сервері немає IPv6
        raise UnavailableError


async def resolve(host: str, port: int) -> list[str]:
    """Усі IP сайту."""
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(address[0]) for *_, address in found]


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 6 and ip not in _USUAL_IPV6:
        return False
    return ip.is_global and not ip.is_multicast
