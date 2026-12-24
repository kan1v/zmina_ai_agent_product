import asyncio
import threading
import time
from typing import Literal

import pytest
from argon2 import PasswordHasher

from app.core import security
from app.core.errors import OverloadedError
from app.core.security import digest, hash_password, new_token, verify_password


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


async def test_verify_accepts_only_the_right_password() -> None:
    password_hash = await hash_password("кавун-2026")

    assert await verify_password("кавун-2026", password_hash)
    assert not await verify_password("кавун-2027", password_hash)


async def test_unknown_person_costs_the_same_work_as_a_wrong_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Інакше за часом відповіді видно, чи є такий акаунт.
    checked: list[str] = []

    class SpyHasher(PasswordHasher):
        def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
            checked.append(str(hash))
            return super().verify(hash, password)

    monkeypatch.setattr(security, "_hasher", SpyHasher())

    assert not await verify_password("кавун-2026", None)
    [dummy] = checked
    parameters = dummy.rsplit("$", 2)[0]
    assert (await hash_password("кавун-2026")).startswith(parameters)


async def test_too_long_queue_is_refused_at_once_and_then_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security, "_hasher", SlowHasher())

    results = await asyncio.gather(
        *[hash_password("кавун") for _ in range(security.MAX_HASHES + 5)], return_exceptions=True
    )

    assert results.count("hash") == security.MAX_HASHES
    assert sum(isinstance(result, OverloadedError) for result in results) == 5
    assert await hash_password("кавун") == "hash"


async def test_cancelled_requests_free_their_place_in_the_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(security, "_hasher", SlowHasher())
    abandoned = [asyncio.create_task(hash_password("кавун")) for _ in range(security.MAX_HASHES)]
    await asyncio.sleep(0.01)
    for task in abandoned:
        task.cancel()
    await asyncio.sleep(0.1)

    results = await asyncio.gather(*[hash_password("кавун") for _ in range(security.MAX_HASHES)])

    assert set(results) == {"hash"}


def test_tokens_are_long_random_and_stored_as_a_digest() -> None:
    first, second = new_token(), new_token()

    assert first != second
    assert len(first) >= 43  # 32 випадкові байти
    assert len(digest(first)) == 32
    assert first.encode() not in digest(first)
