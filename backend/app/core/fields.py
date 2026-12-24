"""Типи полів, спільні для запитів усіх модулів."""

from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, EmailStr, Field, SecretStr, StringConstraints

# Один рядок тексту: без пробілів по краях, переносів і службових символів.
# Символ \x00 PostgreSQL узагалі не зберігає, а \u202e та подібні перевертають текст на екрані.
_FORBIDDEN = r"\x00-\x08\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069"
_ONE_LINE = rf"^[^\t\n{_FORBIDDEN}]*$"
Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=_ONE_LINE),
]
# Те саме для довших текстів, наприклад запитання клієнта.
LongLine = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=300, pattern=_ONE_LINE),
]


def _unix_newlines(value: object) -> object:
    return value.replace("\r\n", "\n") if isinstance(value, str) else value


# Текст із кількох рядків. Windows закінчує рядок двома символами, зберігаємо один.
Paragraphs = Annotated[
    str,
    BeforeValidator(_unix_newlines),
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=2000, pattern=rf"^[^{_FORBIDDEN}]*$"
    ),
]

# Olena@Shop.ua і olena@shop.ua — та сама людина.
Email = Annotated[EmailStr, AfterValidator(str.lower)]

# SecretStr показує зірочки замість значення, якщо запит випадково потрапить у лог.
NewPassword = Annotated[SecretStr, Field(min_length=8, max_length=128)]
# Для входу. Про мінімум не нагадуємо: короткий пароль просто не підійде.
Password = Annotated[SecretStr, Field(max_length=128)]
