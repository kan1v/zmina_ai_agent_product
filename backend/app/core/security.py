import asyncio
import hashlib
import secrets
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.core.config import get_settings
from app.core.errors import OverloadedError

# Один хеш займає 64 МБ пам'яті. Більше чотирьох одночасно не рахуємо, решта чекає.
_hashing_threads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hashing")
# Разом із тими, що чекають. Наступним відмовляємо одразу, щоб черга не росла без кінця.
MAX_HASHES = get_settings().max_hashes
_places = BoundedSemaphore(MAX_HASHES)

_hasher = PasswordHasher()
# Хеш випадкового пароля, якого ніхто не знає.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe())


async def _run_hashing[**P, R](function: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Рахує в окремому потоці, щоб не зупиняти інші запити."""
    if not _places.acquire(blocking=False):
        raise OverloadedError("overloaded", "Зараз забагато запитів. Спробуйте за хвилину")
    future = _hashing_threads.submit(function, *args, **kwargs)
    # Місце звільняє сам потік: клієнт міг розірвати з'єднання, а хеш ще рахується.
    future.add_done_callback(lambda _: _places.release())
    return await asyncio.wrap_future(future)


async def hash_password(password: str) -> str:
    """Argon2id із випадковою сіллю."""
    return await _run_hashing(_hasher.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    """None означає, що такої людини немає.

    Хеш рахуємо й тоді, інакше швидка відмова показала б, що акаунта не існує.
    """
    try:
        await _run_hashing(_hasher.verify, password_hash or _DUMMY_HASH, password)
    except VerifyMismatchError:
        return False
    return password_hash is not None


def new_token() -> str:
    """Випадковий секрет для сесії чи запрошення. Вгадати його неможливо."""
    return secrets.token_urlsafe(32)


def digest(value: str) -> bytes:
    """SHA-256. Для токенів вистачає: вони випадкові, тож перебирати їх, як паролі, марно."""
    return hashlib.sha256(value.encode()).digest()
