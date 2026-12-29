from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select

from app import worker
from app.core.body_limit import MAX_BODY_BYTES
from app.core.db import session_factory
from app.core.queue import Queue
from app.core.retry import MAX_RETRIES
from app.integrations.text_extraction import Limits, Problem
from app.integrations.website import PageProblem
from app.modules.knowledge import service, site_reading
from app.modules.knowledge.models import Chunk, Document, DocumentFailure
from app.modules.knowledge.schemas import FAILURE_MESSAGES
from tests.conftest import Jobs
from tests.integrations import files
from tests.modules.conftest import FakeEmbedder, RunJobs, change_jobs

RULES = "Повернення протягом 14 днів.\n\nДоставка — 80 ₴."


def long_text(chunks: int, word: str = "слово") -> bytes:
    """Текст, з якого вийде рівно стільки фрагментів: кожен абзац займає майже весь."""
    return "\n\n".join(f"{number} {word * 200}"[:1000] for number in range(chunks)).encode()


async def send(client: AsyncClient, content: bytes | str = RULES, name: str = "a.txt") -> Response:
    data = content.encode() if isinstance(content, str) else content
    return await client.post("/knowledge/documents", files={"file": (name, data)})


async def upload(
    client: AsyncClient, content: bytes | str = RULES, name: str = "Умови.txt"
) -> dict[str, Any]:
    response = await send(client, content, name)
    assert response.status_code == 201, response.text
    document: dict[str, Any] = response.json()
    return document


async def documents(client: AsyncClient) -> list[dict[str, Any]]:
    response = await client.get("/knowledge/documents")
    assert response.status_code == 200
    result: list[dict[str, Any]] = response.json()
    return result


async def statuses(client: AsyncClient) -> list[str]:
    return [document["status"] for document in await documents(client)]


async def chunks() -> list[tuple[str, bool]]:
    """Текст кожного фрагмента і чи є в нього вектор."""
    async with session_factory() as session:
        rows = await session.execute(
            select(Chunk.text, Chunk.embedding_model).order_by(Chunk.document_id, Chunk.position)
        )
        return [(row.text, row.embedding_model is not None) for row in rows]


async def stored_files() -> int:
    """Скільки самих файлів ще лежить у базі."""
    async with session_factory() as session:
        found = await session.scalars(select(Document.id).where(Document.content.is_not(None)))
        return len(found.all())


async def test_file_becomes_chunks_with_vectors_in_the_background(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    created = await upload(admin)

    assert created == {
        "id": created["id"],
        "name": "Умови.txt",
        "url": None,
        "pages": None,
        "size": len(RULES.encode()),
        "status": "processing",
        "failure": None,
        "failure_message": None,
    }
    assert await jobs() == [("ingestion", "todo")]

    await run_jobs()

    assert await documents(admin) == [created | {"status": "ready"}]
    assert await chunks() == [(RULES, True)]
    assert embedder.texts == [RULES]
    assert await stored_files() == 0


async def test_long_document_is_done_in_turns_with_others(
    admin: AsyncClient,
    other_admin: AsyncClient,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(worker.CONCURRENCY, Queue.INGESTION, 1)
    monkeypatch.setattr(service, "CHUNKS_PER_TURN", 2)
    await upload(admin, long_text(5))
    await upload(other_admin, "Квіти щодня")

    await run_jobs()

    assert await statuses(admin) == await statuses(other_admin) == ["ready"]
    assert embedder.texts.index("Квіти щодня") == 2
    assert len(embedder.texts) == 6
    assert all(has_vector for _, has_vector in await chunks())


async def test_work_continues_where_it_stopped(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "3 слово"
    await upload(admin, long_text(5))
    await run_jobs()
    assert await statuses(admin) == ["processing"]
    assert [done for _, done in await chunks()] == [True, True, True, False, False]

    embedder.broken_word = None
    embedder.texts.clear()
    await change_jobs("scheduled_at = now()")
    await run_jobs()

    assert await statuses(admin) == ["ready"]
    assert len(await chunks()) == 5
    assert len(embedder.texts) == 2


async def test_finished_document_is_not_processed_again(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await upload(admin)
    await run_jobs()

    await change_jobs("status = 'todo', attempts = 1")
    await run_jobs()
    await change_jobs(f"status = 'todo', attempts = {MAX_RETRIES + 1}")
    await run_jobs()

    assert await statuses(admin) == ["ready"]
    assert len(await chunks()) == len(embedder.texts) == 1


@pytest.mark.parametrize(
    ("content", "failure", "message"),
    [
        (files.scan(password="секрет"), "password", "Файл захищений паролем"),
        (files.scan(), "no_text", "У файлі немає тексту"),
        (b"%PDF-1.7 \x00", "broken", "Файл пошкоджений"),
        (files.JPEG, "unsupported", "PDF, DOCX і TXT"),
    ],
)
async def test_bad_file_shows_the_reason_and_is_not_repeated(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, content: bytes, failure: str, message: str
) -> None:
    await upload(admin, content)

    await run_jobs()

    [document] = await documents(admin)
    assert (document["status"], document["failure"]) == ("failed", failure)
    assert message in document["failure_message"]
    assert await jobs() == [("ingestion", "succeeded")]
    assert await stored_files() == 0


def test_every_reason_is_explained_to_the_person() -> None:
    in_files = {DocumentFailure(problem) for problem in Problem}
    in_sites = {*site_reading.FAILURES.values(), DocumentFailure.SITE_EMPTY}
    assert set(site_reading.FAILURES) == set(PageProblem)
    assert in_files | in_sites | {DocumentFailure.INTERNAL} == set(DocumentFailure)
    assert set(FAILURE_MESSAGES) == set(DocumentFailure)


async def test_our_own_failure_leaves_no_half_done_document(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "3 слово"
    await upload(admin, long_text(5))
    await change_jobs(f"attempts = {MAX_RETRIES}")

    await run_jobs()

    [document] = await documents(admin)
    assert (document["status"], document["failure"]) == ("failed", "internal")
    assert await chunks() == []


async def test_failed_file_can_be_uploaded_again(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "Доставка"
    failed = await upload(admin)
    await change_jobs(f"attempts = {MAX_RETRIES}")
    await run_jobs()

    embedder.broken_word = None
    again = await upload(admin)
    await run_jobs()

    assert again["id"] != failed["id"]
    assert await documents(admin) == [again | {"status": "ready"}]


async def test_same_file_is_not_stored_twice(admin: AsyncClient, other_admin: AsyncClient) -> None:
    await upload(admin)

    response = await send(admin, name="Інша назва.txt")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "document_exists"
    assert len(await documents(admin)) == 1
    await upload(other_admin)  # в іншого бізнесу може бути такий самий файл


async def test_deleted_document_leaves_nothing(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    document = await upload(admin, long_text(5))

    async def delete() -> None:
        response = await admin.delete(f"/knowledge/documents/{document['id']}")
        assert response.status_code == 204

    embedder.while_computing = delete  # саме посеред обробки
    await run_jobs()

    assert await documents(admin) == []
    assert await chunks() == []
    assert len(embedder.texts) == 1
    assert await jobs() == [("ingestion", "succeeded")]
    assert (await admin.delete(f"/knowledge/documents/{document['id']}")).status_code == 404


async def test_document_deleted_while_its_file_is_parsed_leaves_nothing(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = await upload(admin)

    async def slow_extract(content: bytes, limits: Limits) -> str:
        await admin.delete(f"/knowledge/documents/{document['id']}")
        return content.decode()

    monkeypatch.setattr(service, "extract_text", slow_extract)
    await run_jobs()

    assert await documents(admin) == []
    assert await chunks() == []
    assert await jobs() == [("ingestion", "succeeded")]


async def test_business_cannot_touch_documents_of_another(
    admin: AsyncClient, other_admin: AsyncClient
) -> None:
    document = await upload(admin)

    assert await documents(other_admin) == []
    url = f"/knowledge/documents/{document['id']}"
    assert (await other_admin.delete(url)).status_code == 404
    assert await documents(admin) == [document]


async def test_only_admin_manages_documents(app: FastAPI, manager: AsyncClient) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as stranger:
        assert (await send(stranger)).status_code == 401

    assert (await send(manager)).status_code == 403
    assert (await manager.get("/knowledge/documents")).status_code == 403
    assert (await manager.delete(f"/knowledge/documents/{uuid4()}")).status_code == 403


async def test_file_size_is_limited(admin: AsyncClient) -> None:
    limit = service.MAX_FILE_BYTES

    assert (await send(admin, b"a" * limit)).status_code == 201
    slightly = await send(admin, b"a" * (limit + 1))
    much = await send(admin, b"a" * (limit * 2))

    assert (slightly.status_code, much.status_code) == (413, 413)
    assert slightly.json()["error"]["code"] == "file_too_large"
    assert "10 МБ" in slightly.json()["error"]["message"]
    assert len(await documents(admin)) == 1


async def test_other_addresses_still_accept_only_small_requests(admin: AsyncClient) -> None:
    body = {"question": "Де ви?", "answer": "а" * MAX_BODY_BYTES}

    assert (await admin.post("/knowledge/faq", json=body)).status_code == 413


async def test_number_of_documents_is_limited(
    admin: AsyncClient, other_admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_DOCUMENTS", 1)
    await upload(admin)

    response = await send(admin, "Інший текст")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "documents_limit"
    await upload(other_admin)


async def test_waiting_documents_move_new_faq_further_in_the_queue(
    admin: AsyncClient,
    other_admin: AsyncClient,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(worker.CONCURRENCY, Queue.INGESTION, 1)
    await upload(admin, "Перший файл")
    await admin.post("/knowledge/faq", json={"question": "Де ви?", "answer": "У Києві"})
    await upload(other_admin, "Квіти щодня")

    await run_jobs()

    assert embedder.texts == ["Перший файл", "Квіти щодня", "Де ви?\nУ Києві"]


@pytest.mark.parametrize(
    ("sent", "shown"),
    [
        ("C:\\Документи\\Прайс.pdf", "Прайс.pdf"),
        ("../../etc/passwd", "passwd"),
        ("Прайс\u202efdp.exe", "Прайсfdp.exe"),
        ("н" * 300 + ".txt", "н" * 200),
        ("\u200b", "Без назви"),
    ],
)
async def test_file_name_is_only_a_label(admin: AsyncClient, sent: str, shown: str) -> None:
    assert (await upload(admin, name=sent))["name"] == shown


async def test_request_without_a_file_is_refused(admin: AsyncClient) -> None:
    response = await admin.post("/knowledge/documents")

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == [{"field": "file", "code": "missing"}]


async def test_list_is_given_in_pages(admin: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "DOCUMENTS_PAGE", 2)
    added = [await upload(admin, f"Текст {number}") for number in range(3)]

    first = await documents(admin)
    page = await admin.get("/knowledge/documents", params={"after": first[-1]["id"]})

    assert first + page.json() == added
