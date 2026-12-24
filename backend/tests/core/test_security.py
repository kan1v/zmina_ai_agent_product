import asyncio
import threading
import time

import pytest
from argon2 import PasswordHasher

from app.core import security
from app.core.security import hash_password


async def test_hash_hides_the_password_but_can_confirm_it() -> None:
    password_hash = await hash_password("кавун-2026")

    assert password_hash.startswith("$argon2id$")
    assert "кавун" not in password_hash
    assert PasswordHasher().verify(password_hash, "кавун-2026")


async def test_same_password_gets_different_hashes() -> None:
    assert await hash_password("кавун-2026") != await hash_password("кавун-2026")


class SlowHasher:
    """Замість хешування чекає й рахує, скільки викликів ідуть одночасно."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = self.most = 0

    def hash(self, password: str) -> str:
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.05)
        with self.lock:
            self.running -= 1
        return "hash"


async def test_only_four_hashes_run_at_once_even_if_requests_are_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hasher = SlowHasher()
    monkeypatch.setattr(security, "_hasher", hasher)

    abandoned = [asyncio.create_task(hash_password("кавун")) for _ in range(4)]
    await asyncio.sleep(0.01)
    for task in abandoned:
        task.cancel()
    await asyncio.gather(*[hash_password("кавун") for _ in range(8)])

    assert hasher.most == 4
