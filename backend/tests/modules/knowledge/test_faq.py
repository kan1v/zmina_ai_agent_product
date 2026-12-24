from time import time
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app import worker
from app.core import queue
from app.core.db import engine, session_factory
from app.core.queue import Queue, queue_app
from app.core.retry import MAX_RETRIES
from app.modules.knowledge import service
from app.modules.knowledge.models import FaqEntry
from app.modules.system.tasks import retry_stalled
from tests.conftest import Jobs
from tests.modules.knowledge.conftest import FakeEmbedder, RunJobs

DELIVERY = {"question": "Скільки коштує доставка?", "answer": "Новою поштою — 80 грн."}


async def add(client: AsyncClient, **changes: str) -> dict[str, Any]:
    response = await client.post("/knowledge/faq", json=DELIVERY | changes)
    assert response.status_code == 201, response.text
    entry: dict[str, Any] = response.json()
    return entry


async def entries(client: AsyncClient) -> list[dict[str, Any]]:
    response = await client.get("/knowledge/faq")
    assert response.status_code == 200
    result: list[dict[str, Any]] = response.json()
    return result


async def statuses(client: AsyncClient) -> list[str]:
    return [entry["status"] for entry in await entries(client)]


async def saved_vector() -> tuple[float | None, str | None]:
    """Перше число вектора (довжина тексту) і назва моделі."""
    async with session_factory() as session:
        row = (await session.execute(select(FaqEntry.embedding, FaqEntry.embedding_model))).one()
    return (row.embedding[0] if row.embedding is not None else None, row.embedding_model)


async def change_jobs(assignments: str) -> None:
    async with engine.begin() as connection:
        await connection.execute(text(f"UPDATE procrastinate_jobs SET {assignments}"))  # noqa: S608


async def test_new_entry_gets_its_vector_in_the_background(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    created = await add(admin)

    assert created == {"id": created["id"], "status": "processing"} | DELIVERY
    assert await jobs() == [("ingestion", "todo")]
    assert await saved_vector() == (None, None)

    await run_jobs()

    full_text = "Скільки коштує доставка?\nНовою поштою — 80 грн."
    assert await statuses(admin) == ["ready"]
    assert embedder.texts == [full_text]
    assert await saved_vector() == (len(full_text), "test-model")


async def test_changed_text_gets_a_new_vector(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    entry = await add(admin)
    await run_jobs()

    response = await admin.patch(f"/knowledge/faq/{entry['id']}", json={"answer": "Безкоштовно"})

    assert response.status_code == 200
    assert response.json() == entry | {"answer": "Безкоштовно"}
    # Старий вектор лишається, поки рахується новий: запис не зникає з пошуку.
    assert (await saved_vector())[0] is not None
    await run_jobs()
    assert await statuses(admin) == ["ready"]
    assert await saved_vector() == (len("Скільки коштує доставка?\nБезкоштовно"), "test-model")


async def test_same_text_is_not_computed_again(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    entry = await add(admin)
    await run_jobs()

    response = await admin.patch(f"/knowledge/faq/{entry['id']}", json=DELIVERY)
    await run_jobs()

    assert response.json()["status"] == "ready"
    assert len(embedder.texts) == 1


async def test_vector_of_an_outdated_text_is_thrown_away(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    entry = await add(admin)

    async def edit() -> None:
        # Якби воркер тримав запис заблокованим, ця зміна чекала б на модель.
        await admin.patch(f"/knowledge/faq/{entry['id']}", json={"answer": "Безкоштовно"})
        assert await saved_vector() == (None, None)

    embedder.while_computing = edit
    await run_jobs()

    assert len(embedder.texts) == 2
    assert await statuses(admin) == ["ready"]
    assert await saved_vector() == (len("Скільки коштує доставка?\nБезкоштовно"), "test-model")


async def test_edits_of_a_waiting_entry_share_one_job(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    entry = await add(admin)
    for price in ("90 грн", "100 грн", "Безкоштовно"):
        await admin.patch(f"/knowledge/faq/{entry['id']}", json={"answer": price})

    assert await jobs() == [("ingestion", "todo")]
    await run_jobs()

    assert await statuses(admin) == ["ready"]
    assert embedder.texts == ["Скільки коштує доставка?\nБезкоштовно"]


async def test_business_with_many_entries_does_not_delay_another(
    admin: AsyncClient,
    other_admin: AsyncClient,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(worker.CONCURRENCY, Queue.INGESTION, 1)
    for number in range(3):
        await add(admin, question=f"Запитання {number}?")
    await add(other_admin, question="Ви відчинені?")

    await run_jobs()

    order = [embedded.split("\n")[0] for embedded in embedder.texts]
    assert order == ["Запитання 0?", "Ви відчинені?", "Запитання 1?", "Запитання 2?"]


async def test_endless_edits_do_not_stop_another_business(
    admin: AsyncClient,
    other_admin: AsyncClient,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(worker.CONCURRENCY, Queue.INGESTION, 1)
    now = time()
    monkeypatch.setattr(queue, "time", lambda: now)
    endless = await add(admin, question="Без упину?")
    for number in range(3):
        await add(other_admin, question=f"Запитання {number}?")

    async def edit_again() -> None:
        nonlocal now
        now += 5  # стільки приблизно рахується довгий текст
        if len(embedder.texts) < 15:
            url = f"/knowledge/faq/{endless['id']}"
            await admin.patch(url, json={"answer": f"Правка {len(embedder.texts)}"})
            embedder.while_computing = edit_again

    embedder.while_computing = edit_again
    await run_jobs()

    order = [embedded.split("\n")[0] for embedded in embedder.texts]
    assert len(order) >= 15
    assert "Запитання 2?" in order[:8]


async def test_job_that_already_did_its_work_changes_nothing(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    """Воркер зник одразу після збереження вектора, і завдання повернулося в чергу."""
    await add(admin)
    await run_jobs()

    await change_jobs("status = 'todo', attempts = 1")
    await run_jobs()
    await change_jobs(f"status = 'todo', attempts = {MAX_RETRIES + 1}")
    await run_jobs()

    assert await statuses(admin) == ["ready"]
    assert len(embedder.texts) == 1


async def test_deleted_entry_disappears_and_its_job_does_nothing(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    entry = await add(admin)

    response = await admin.delete(f"/knowledge/faq/{entry['id']}")
    await run_jobs()

    assert response.status_code == 204
    assert await entries(admin) == []
    assert await jobs() == [("ingestion", "succeeded")]
    assert embedder.texts == []
    assert (await admin.delete(f"/knowledge/faq/{entry['id']}")).status_code == 404


async def test_failed_entry_is_tried_again_and_does_not_delay_others(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "доставка"
    await add(admin)
    await add(admin, question="Де ви?", answer="У Полтаві")

    await run_jobs()

    assert await statuses(admin) == ["processing", "ready"]
    assert sorted(await jobs()) == [("ingestion", "succeeded"), ("ingestion", "todo")]


async def test_entry_fails_after_the_last_try_and_saving_it_again_restarts(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "доставка"
    entry = await add(admin)
    await change_jobs(f"attempts = {MAX_RETRIES}")

    await run_jobs()

    assert await statuses(admin) == ["failed"]
    assert await jobs() == [("ingestion", "failed")]

    embedder.broken_word = None
    response = await admin.patch(f"/knowledge/faq/{entry['id']}", json=DELIVERY)
    assert response.json()["status"] == "processing"
    await run_jobs()
    assert await statuses(admin) == ["ready"]


@pytest.mark.parametrize("attempts", [MAX_RETRIES, MAX_RETRIES + 1])
async def test_failure_that_could_not_be_saved_is_saved_later(
    admin: AsyncClient,
    jobs: Jobs,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
    attempts: int,
) -> None:
    async def database_is_gone(*args: object) -> None:
        raise ConnectionError

    embedder.broken_word = "доставка"
    await add(admin)
    await change_jobs(f"attempts = {attempts}")
    with monkeypatch.context() as patch:
        patch.setattr(service, "mark_faq_failed", database_is_gone)
        await run_jobs()
    assert await statuses(admin) == ["processing"]
    assert await jobs() == [("ingestion", "todo")]

    await change_jobs("scheduled_at = now()")
    await run_jobs()

    assert await statuses(admin) == ["failed"]


async def test_killed_worker_does_not_lose_the_job(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs
) -> None:
    await add(admin)
    # Так виглядає завдання, чий воркер зник: виконується, але ніким.
    await change_jobs("status = 'doing', worker_id = NULL")
    await run_jobs()
    assert await statuses(admin) == ["processing"]

    async with queue_app.open_async():
        await retry_stalled(0)
    await run_jobs()

    assert await statuses(admin) == ["ready"]


async def test_job_that_keeps_killing_the_worker_is_given_up(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await add(admin)
    await change_jobs(f"attempts = {MAX_RETRIES + 1}")

    await run_jobs()

    assert await statuses(admin) == ["failed"]
    assert embedder.texts == []


async def test_business_cannot_touch_entries_of_another(
    admin: AsyncClient, other_admin: AsyncClient
) -> None:
    entry = await add(admin)
    url = f"/knowledge/faq/{entry['id']}"

    assert await entries(other_admin) == []
    assert (await other_admin.patch(url, json={"answer": "Зламано"})).status_code == 404
    assert (await other_admin.delete(url)).status_code == 404
    assert await entries(admin) == [entry]


async def test_unknown_entry_is_not_found(admin: AsyncClient) -> None:
    response = await admin.patch(f"/knowledge/faq/{uuid4()}", json={"answer": "Так"})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "faq_not_found"


async def test_only_admin_manages_knowledge(app: FastAPI, admin: AsyncClient) -> None:
    token = (await admin.post("/team/invites", json={"email": "taras@navushnyk.ua"})).json()[
        "token"
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as manager:
        assert (await manager.get("/knowledge/faq")).status_code == 401
        form = {"token": token, "name": "Тарас", "password": "диня-2026"}
        assert (await manager.post("/auth/invites/accept", json=form)).status_code == 201

        url = f"/knowledge/faq/{uuid4()}"
        assert (await manager.get("/knowledge/faq")).status_code == 403
        assert (await manager.post("/knowledge/faq", json=DELIVERY)).status_code == 403
        assert (await manager.patch(url, json=DELIVERY)).status_code == 403
        assert (await manager.delete(url)).status_code == 403


@pytest.mark.parametrize(
    "changes",
    [
        {"question": "  "},
        {"question": "а" * 301},
        {"question": "Два\nрядки?"},
        {"answer": ""},
        {"answer": "а" * 2001},
        {"answer": "прихований\u202eтекст"},
        {"answer": "нуль\x00"},
    ],
)
async def test_bad_text_is_refused(admin: AsyncClient, changes: dict[str, str]) -> None:
    entry = await add(admin)

    created = await admin.post("/knowledge/faq", json=DELIVERY | changes)
    updated = await admin.patch(f"/knowledge/faq/{entry['id']}", json=changes)

    assert (created.status_code, updated.status_code) == (422, 422)
    assert await entries(admin) == [entry]


async def test_answer_keeps_its_lines(admin: AsyncClient) -> None:
    entry = await add(admin, answer="Самовивіз:\r\n\r\n- Полтава\r\n- Київ\n")

    assert entry["answer"] == "Самовивіз:\n\n- Полтава\n- Київ"


async def test_number_of_entries_is_limited(
    admin: AsyncClient, other_admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_FAQ", 2)
    await add(admin)
    await add(admin)

    response = await admin.post("/knowledge/faq", json=DELIVERY)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "faq_limit"
    assert len(await entries(admin)) == 2
    await add(other_admin)  # ліміт в кожного бізнесу свій


async def test_list_is_given_in_pages(admin: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "FAQ_PAGE", 2)
    added = [await add(admin, question=f"Запитання {number}?") for number in range(3)]

    first = await entries(admin)
    rest = (await admin.get("/knowledge/faq", params={"after": first[-1]["id"]})).json()

    assert first + rest == added
