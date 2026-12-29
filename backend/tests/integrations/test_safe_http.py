import asyncio

import httpcore
import pytest

from app.integrations import safe_http
from app.integrations.safe_http import SafeClient, UnavailableError
from tests.integrations.internet import PUBLIC_IP, Internet, Reply


async def get(url: str, max_bytes: int = 1000) -> safe_http.Response:
    async with SafeClient() as client:
        return await client.get(url, max_bytes)


async def test_connects_to_the_checked_ip_and_names_the_site(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/a?b=1": "Вітаємо"})

    response = await get("http://navushnyk.ua/a?b=1")

    assert (response.status, response.body.decode()) == (200, "Вітаємо")
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert internet.connections == [(PUBLIC_IP, 80)]
    assert internet.headers[0]["host"] == "navushnyk.ua"
    # За цим іменем сайт упізнає нас у robots.txt.
    assert safe_http.NAME in internet.headers[0]["user-agent"]


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.18.0.2",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104  # перевіряємо, що сюди не з'єднуємося
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "::ffff:8.8.8.8",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
        "2001:0:7f00:1::",
        "ff0e::1",
        "не адреса",
    ],
)
async def test_site_with_an_internal_ip_is_not_opened(internet: Internet, ip: str) -> None:
    internet.add("evil.ua", {"/": "таємниця"}, ip=ip)

    with pytest.raises(UnavailableError):
        await get("http://evil.ua/")

    assert internet.connections == []


async def test_one_internal_ip_among_public_is_enough_to_refuse(internet: Internet) -> None:
    internet.add("evil.ua", {"/": "таємниця"})
    internet.addresses["evil.ua"] = [PUBLIC_IP, "127.0.0.1"]

    with pytest.raises(UnavailableError):
        await get("http://evil.ua/")

    assert internet.connections == []


async def test_public_ipv6_is_allowed(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": "Вітаємо"}, ip="2606:4700::1111")

    assert (await get("http://navushnyk.ua/")).status == 200


async def test_changed_dns_does_not_change_the_ip_we_connect_to(
    internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DNS rebinding: перша відповідь DNS публічна, наступні внутрішні."""
    internet.add("evil.ua", {"/": "сторінка"})
    answers = iter([[PUBLIC_IP], ["127.0.0.1"]])

    async def resolve(host: str, port: int) -> list[str]:
        return next(answers)

    monkeypatch.setattr(safe_http, "resolve", resolve)

    assert (await get("http://evil.ua/")).status == 200
    assert internet.connections == [(PUBLIC_IP, 80)]
    with pytest.raises(UnavailableError):
        await get("http://evil.ua/")
    assert len(internet.connections) == 1


@pytest.mark.parametrize("url", ["http://navushnyk.ua:5432/", "https://navushnyk.ua:80/"])
async def test_only_web_ports_are_opened(internet: Internet, url: str) -> None:
    internet.add("navushnyk.ua", {"/": "Вітаємо"})

    with pytest.raises(UnavailableError):
        await get(url)

    assert all(port in (80, 443) for _, port in internet.connections)


async def test_next_ip_is_tried_when_the_first_does_not_answer(
    internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    internet.add("navushnyk.ua", {"/": "Вітаємо"})
    internet.addresses["navushnyk.ua"] = ["2606:4700::1111", PUBLIC_IP]
    connect = internet.connect_tcp

    async def without_ipv6(host: str, *args: object, **kwargs: object) -> object:
        if ":" in host:
            raise httpcore.ConnectError
        return await connect(host, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(internet, "connect_tcp", without_ipv6)

    assert (await get("http://navushnyk.ua/")).status == 200


async def test_only_the_beginning_of_a_big_page_is_read(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": Reply(b"a" * 5_000_000)})

    assert (await get("http://navushnyk.ua/", max_bytes=1000)).body == b"a" * 1000


async def test_redirect_is_only_reported(internet: Internet) -> None:
    internet.add("navushnyk.ua", {"/": Reply(status=302, headers={"Location": "http://10.0.0.1/"})})

    response = await get("http://navushnyk.ua/")

    assert (response.status, response.headers["location"]) == (302, "http://10.0.0.1/")
    assert len(internet.connections) == 1


@pytest.mark.parametrize("host", ["nemaye.ua", "db", "xn--.ua"])
async def test_unknown_site_is_unavailable(internet: Internet, host: str) -> None:
    with pytest.raises(UnavailableError):
        await get(f"http://{host}/")


async def test_answer_which_is_not_http_is_unavailable(
    internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    internet.add("navushnyk.ua", {"/": "Вітаємо"})
    monkeypatch.setattr(Reply, "to_bytes", lambda self: b"SSH-2.0-OpenSSH\r\n\r\n")

    with pytest.raises(UnavailableError):
        await get("http://navushnyk.ua/")


async def test_real_dns_answer_is_checked() -> None:
    """Без підмін: localhost справді веде на цей комп'ютер."""
    server = await asyncio.start_server(lambda reader, writer: None, "127.0.0.1")
    async with server:
        assert "127.0.0.1" in await safe_http.resolve("localhost", 80)
        with pytest.raises(UnavailableError):
            await get("http://localhost/")
