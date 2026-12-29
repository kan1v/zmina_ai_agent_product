"""Несправжній інтернет: сайти з тестів відповідають справжнім сервером на цьому комп'ютері."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field

import httpcore

PUBLIC_IP = "93.184.215.14"


@dataclass
class Reply:
    body: str | bytes = ""
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    # Скільки секунд сервер мовчить перед відповіддю.
    delay: float = 0

    def to_bytes(self) -> bytes:
        body = self.body.encode() if isinstance(self.body, str) else self.body
        headers = {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Length": str(len(body)),
        } | self.headers
        lines = "".join(f"{name}: {value}\r\n" for name, value in headers.items())
        return f"HTTP/1.1 {self.status} X\r\n{lines}\r\n".encode() + body


def moved(address: str) -> Reply:
    return Reply(status=301, headers={"Location": address})


class Internet(httpcore.AnyIOBackend):
    """Знає IP кожного сайту. Замість з'єднання з цим IP веде на наш сервер і запам'ятовує його."""

    def __init__(self) -> None:
        self.addresses: dict[str, list[str]] = {}
        self.pages: dict[str, Reply] = {}
        self.requests: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.connections: list[tuple[str, int]] = []
        self._port = 0

    def add(self, host: str, pages: dict[str, str | Reply], ip: str = PUBLIC_IP) -> None:
        self.addresses[host] = [ip]
        for path, page in pages.items():
            self.pages[host + path] = page if isinstance(page, Reply) else Reply(page)

    async def resolve(self, host: str, port: int) -> list[str]:
        if host not in self.addresses:
            raise OSError("такого сайту немає")
        return self.addresses[host]

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109  # так вимагає httpcore
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        self.connections.append((host, port))
        return await super().connect_tcp("127.0.0.1", self._port, timeout)

    async def start(self) -> asyncio.Server:
        server = await asyncio.start_server(self._answer, "127.0.0.1")
        self._port = server.sockets[0].getsockname()[1]
        return server

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while request := await reader.readuntil(b"\r\n\r\n"):
                first, *lines = request.decode().strip().split("\r\n")
                headers = {
                    name.lower(): value for name, value in (line.split(": ", 1) for line in lines)
                }
                address = headers["host"] + first.split()[1]
                self.requests.append(address)
                self.headers.append(headers)
                reply = self.pages.get(address, Reply("Немає", status=404))
                await asyncio.sleep(reply.delay)
                writer.write(reply.to_bytes())
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
