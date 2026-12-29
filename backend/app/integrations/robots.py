"""Правила robots.txt: які сторінки сайт просить не читати (стандарт RFC 9309).

Стандартна бібліотека не розуміє * і $, а вони є в більшості магазинів. Готові бібліотеки
роблять із правил регулярні вирази, і чужий файл міг би надовго зупинити воркер.
"""

from collections.abc import Iterator
from urllib.parse import quote, urlsplit

from app.integrations.safe_http import NAME
from app.integrations.web_address import SAFE

# Скільки правил беремо і скільки в них разом символів. У великих магазинів їх кілька сотень.
MAX_RULES = 2000
MAX_RULES_LENGTH = 50_000


class Robots:
    def __init__(self, text: str = "") -> None:
        """Без тексту дозволено все."""
        ours, common = _Group(), _Group()
        # Чиї правила зараз читаємо. Кілька імен поспіль мають спільні правила.
        reading: set[_Group] = set()
        named_us = False
        after_name = False
        for key, value in _fields(text):
            if key == "user-agent":
                if not after_name:
                    reading = set()
                after_name = True
                if value.lower() == NAME.lower():
                    named_us = True
                    reading.add(ours)
                elif value == "*":
                    reading.add(common)
            elif key in ("allow", "disallow"):
                after_name = False
                for group in reading:
                    group.add(value, allow=key == "allow")
        # Правила саме для нас скасовують загальні.
        self._rules = (ours if named_us else common).rules

    def allows(self, url: str) -> bool:
        """Діє найдовше правило, яке підходить. Якщо такі є в обох списках, сторінка дозволена."""
        parts = urlsplit(url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        matching = [(len(rule), allow) for rule, allow in self._rules if _matches(rule, path)]
        return max(matching)[1] if matching else True


class _Group:
    def __init__(self) -> None:
        self.rules: list[tuple[str, bool]] = []
        self._length = 0

    def add(self, rule: str, *, allow: bool) -> None:
        self._length += len(rule)
        if rule and len(self.rules) < MAX_RULES and self._length <= MAX_RULES_LENGTH:
            self.rules.append((quote(rule, safe=SAFE + "?"), allow))


def _fields(text: str) -> Iterator[tuple[str, str]]:
    for line in text.splitlines():
        key, colon, value = line.partition("#")[0].partition(":")
        if colon:
            yield key.strip().lower(), value.strip()


def _matches(rule: str, path: str) -> bool:
    """* — будь-які символи, $ — кінець адреси. Без $ досить збігу на початку."""
    until_end = rule.endswith("$")
    first, *rest = rule.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    position = len(first)
    if not rest:
        return not until_end or position == len(path)
    # Кожну частину беремо якнайраніше: тоді для решти лишається найбільше місця.
    for part in rest[:-1]:
        found = path.find(part, position)
        if found < 0:
            return False
        position = found + len(part)
    if until_end:
        return path.endswith(rest[-1]) and len(path) - len(rest[-1]) >= position
    return path.find(rest[-1], position) >= 0
