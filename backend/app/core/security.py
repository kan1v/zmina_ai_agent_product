import asyncio
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher

# Один хеш займає 64 МБ пам'яті. Більше чотирьох одночасно не рахуємо, решта чекає.
_hashing_threads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hashing")
_hasher = PasswordHasher()


async def hash_password(password: str) -> str:
    """Argon2id із випадковою сіллю. Рахує в окремому потоці, щоб не зупиняти інші запити."""
    return await asyncio.get_running_loop().run_in_executor(
        _hashing_threads, _hasher.hash, password
    )
