"""Адреси сторінок: одна сторінка завжди записана однаково."""

import re
from urllib.parse import quote, urljoin, urlsplit

DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_LENGTH = 2000

# Остання частина починається з літери, тому IP-адреси й localhost сюди не підходять.
_HOST = re.compile(r"([a-z0-9_-]+\.)+[a-z][a-z0-9-]+")
# Символи, які мають в адресі своє значення. Решту записуємо через %.
SAFE = "/%:@!$&'()*+,;=~"


def parse_site_address(typed: str) -> str | None:
    """Адреса, яку ввела людина: часто без https:// і з пробілами."""
    typed = typed.strip()
    return normalize(typed if "://" in typed else f"https://{typed}")


def normalize(address: str, base: str = "") -> str | None:
    """Повна адреса без якоря (#). None, якщо це не звичайна адреса сайту.

    base — сторінка, на якій знайшли посилання.
    """
    try:
        parts = urlsplit(urljoin(base, address.strip()))
        port = parts.port
        # Мій-магазин.укр у мережі називається xn--….xn--j1amh.
        host = (parts.hostname or "").encode("idna").decode()
        path = quote(parts.path or "/", safe=SAFE)
        query = quote(parts.query, safe=SAFE + "?")
    except ValueError:  # зокрема помилки кодування
        return None
    if parts.scheme not in DEFAULT_PORTS or port not in (None, DEFAULT_PORTS[parts.scheme]):
        return None
    if parts.username is not None or not _HOST.fullmatch(host):
        return None
    url = f"{parts.scheme}://{host}{path}" + (f"?{query}" if query else "")
    return url if len(url) <= MAX_LENGTH else None


def is_same_site(first: str, second: str) -> bool:
    return site_name(first) == site_name(second)


def site_name(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def readable_site_name(url: str) -> str:
    """Назва для людини: навушник.укр, а не xn--80aagsp3aw5i.xn--j1amh."""
    name = site_name(url)
    try:
        return name.encode().decode("idna")
    except UnicodeError:
        return name
