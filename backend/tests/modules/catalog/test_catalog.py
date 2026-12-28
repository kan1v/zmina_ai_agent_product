import asyncio
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import worker
from app.core.db import engine, session_factory
from app.core.queue import Queue
from app.core.retry import MAX_RETRIES
from app.integrations.embeddings import EMBEDDING_SIZE
from app.modules.catalog import price_list_reader, repository, service
from app.modules.catalog.models import Product
from app.modules.catalog.price_list import PriceList, read_price_list
from tests.conftest import Jobs
from tests.modules.conftest import FakeEmbedder, RunJobs, change_jobs

HEADER = "Артикул;Назва;Категорія;Опис;Ціна;Наявність"
HEADPHONES = "NB-1;Навушники;Аудіо;Бездротові;1 890,00;так"
CASE = "CH-1;Чохол;Аксесуари;;200;ні"
HEADPHONES_TEXT = "Навушники\nАудіо\nБездротові"


async def send(
    client: AsyncClient, *lines: str, header: str = HEADER, full: bool = False
) -> Response:
    content = "\n".join([header, *lines]).encode()
    return await client.post(
        "/catalog/import", files={"file": ("a.csv", content)}, params={"full": full}
    )


async def load(client: AsyncClient, *lines: str, header: str = HEADER, full: bool = False) -> Any:
    response = await send(client, *lines, header=header, full=full)
    assert response.status_code == 200, response.text
    return response.json()


async def products(client: AsyncClient) -> list[dict[str, Any]]:
    response = await client.get("/catalog/products")
    assert response.status_code == 200
    result: list[dict[str, Any]] = response.json()
    return result


async def by_sku(client: AsyncClient) -> dict[str, dict[str, Any]]:
    return {product["sku"]: product for product in await products(client)}


def result(**numbers: int) -> dict[str, Any]:
    empty = {"created": 0, "updated": 0, "unchanged": 0, "marked_absent": 0, "failed": 0}
    return empty | numbers | {"errors": []}


async def has_vectors() -> dict[str, bool]:
    async with session_factory() as session:
        rows = await session.execute(select(Product.sku, Product.embedding_model))
        return {row.sku: row.embedding_model is not None for row in rows}


async def test_products_get_vectors_in_the_background(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    assert await load(admin, HEADPHONES, CASE) == result(created=2)

    saved = await products(admin)
    assert saved[0] == {
        "id": saved[0]["id"],
        "sku": "NB-1",
        "name": "Навушники",
        "category": "Аудіо",
        "description": "Бездротові",
        "price": "1890.00",
        "in_stock": True,
        "status": "processing",
    }
    assert await jobs() == [("ingestion", "todo")]

    await run_jobs()

    assert [product["status"] for product in await products(admin)] == ["ready", "ready"]
    assert await has_vectors() == {"NB-1": True, "CH-1": True}
    assert embedder.texts == [HEADPHONES_TEXT, "Чохол\nАксесуари"]


async def test_same_file_twice_changes_nothing(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await load(admin, HEADPHONES, CASE)
    await run_jobs()
    before = await products(admin)

    assert await load(admin, HEADPHONES, CASE) == result(unchanged=2)

    assert await products(admin) == before
    assert len(await jobs()) == 1
    assert len(embedder.texts) == 2


async def test_price_and_availability_do_not_run_the_model(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await load(admin, HEADPHONES)
    await run_jobs()

    assert await load(admin, "NB-1;Навушники;Аудіо;Бездротові;1 799,99;ні") == result(updated=1)

    [product] = await products(admin)
    assert (product["price"], product["in_stock"]) == ("1799.99", False)
    assert product["status"] == "ready"
    assert len(embedder.texts) == 1


async def test_new_name_is_processed_again(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await load(admin, HEADPHONES, CASE)
    await run_jobs()

    await load(admin, "NB-1;Навушники Pro;Аудіо;Бездротові;1890;так", CASE)
    assert (await by_sku(admin))["NB-1"]["status"] == "processing"
    # Старий вектор лишається, поки рахується новий: товар не зникає з пошуку.
    assert await has_vectors() == {"NB-1": True, "CH-1": True}
    await run_jobs()

    assert {product["status"] for product in await products(admin)} == {"ready"}
    assert embedder.texts[2:] == ["Навушники Pro\nАудіо\nБездротові"]


async def test_columns_absent_from_the_file_keep_their_values(admin: AsyncClient) -> None:
    await load(admin, HEADPHONES)

    await load(admin, "NB-1;Навушники;1500", "NEW;Кабель;", header="Артикул;Назва;Ціна")

    saved = await by_sku(admin)
    assert (saved["NB-1"]["description"], saved["NB-1"]["price"]) == ("Бездротові", "1500.00")
    assert saved["NEW"] == {
        "id": saved["NEW"]["id"],
        "sku": "NEW",
        "name": "Кабель",
        "category": "",
        "description": "",
        "price": None,
        "in_stock": True,
        "status": "processing",
    }


async def test_bad_rows_are_listed_and_the_rest_is_saved(admin: AsyncClient) -> None:
    answer = await load(admin, HEADPHONES, "CH-1;Чохол;;;дорого;так")

    assert (answer["created"], answer["failed"]) == (1, 1)
    [error] = answer["errors"]
    assert error["line"] == 3 and "Незрозуміла ціна" in error["message"]
    assert list(await by_sku(admin)) == ["NB-1"]


async def test_only_first_errors_are_listed_but_all_are_counted(
    admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "ERRORS_SHOWN", 2)

    answer = await load(admin, *["A;;;;1;так"] * 5)

    assert (answer["failed"], len(answer["errors"])) == (5, 2)


async def test_partial_file_does_not_touch_other_products(admin: AsyncClient) -> None:
    await load(admin, HEADPHONES)

    await load(admin, CASE)

    assert (await by_sku(admin))["NB-1"]["in_stock"] is True


async def test_full_price_list_marks_missing_products_as_absent(
    admin: AsyncClient, other_admin: AsyncClient
) -> None:
    await load(admin, HEADPHONES, CASE)
    await load(other_admin, HEADPHONES)

    # CH-1 уже був відсутній, тому його не рахуємо.
    assert await load(admin, "NEW;Кабель;;;50;так", full=True) == result(created=1, marked_absent=1)

    saved = await by_sku(admin)
    assert {sku: product["in_stock"] for sku, product in saved.items()} == {
        "NB-1": False,
        "CH-1": False,
        "NEW": True,
    }
    assert (await by_sku(other_admin))["NB-1"]["in_stock"] is True


async def test_full_price_list_with_errors_hides_nothing(admin: AsyncClient) -> None:
    await load(admin, HEADPHONES)

    answer = await load(admin, CASE, "NB-1;Навушники;;;дорого;так", full=True)

    assert (answer["marked_absent"], answer["failed"]) == (0, 1)
    assert (await by_sku(admin))["NB-1"]["in_stock"] is True


async def test_unreadable_file_is_refused(admin: AsyncClient) -> None:
    response = await send(admin, "A;1", header="Артикул;Ціна")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_price_list"
    assert "назва" in response.json()["error"]["message"]


async def test_number_of_products_is_limited(
    admin: AsyncClient, other_admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_PRODUCTS", 2)
    await load(admin, HEADPHONES, CASE)

    response = await send(admin, HEADPHONES, "NEW;Кабель;;;50;так")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "products_limit"
    assert set(await by_sku(admin)) == {"NB-1", "CH-1"}
    assert await load(admin, HEADPHONES, CASE) == result(unchanged=2)  # оновлювати можна
    await load(other_admin, HEADPHONES)


async def test_file_size_is_limited(admin: AsyncClient) -> None:
    content = b"a" * (service.MAX_FILE_BYTES + 1)

    response = await admin.post("/catalog/import", files={"file": ("a.csv", content)})

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "file_too_large"


async def test_big_catalog_is_done_in_turns_with_others(
    admin: AsyncClient,
    other_admin: AsyncClient,
    jobs: Jobs,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(worker.CONCURRENCY, Queue.INGESTION, 1)
    monkeypatch.setattr(service, "PRODUCTS_PER_TURN", 2)
    await load(admin, *[f"A{number};Товар {number};;;1;так" for number in range(5)])
    await load(other_admin, "B;Квіти;;;1;так")

    await run_jobs()

    assert embedder.texts.index("Квіти") == 2
    assert len(embedder.texts) == 6
    assert all((await has_vectors()).values())


async def test_second_import_does_not_add_a_second_job(admin: AsyncClient, jobs: Jobs) -> None:
    await load(admin, HEADPHONES)
    await load(admin, CASE)

    assert await jobs() == [("ingestion", "todo")]


async def test_import_during_processing_is_not_forgotten(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    async def change() -> None:
        # Той самий товар з новою назвою і ще один новий, поки модель рахує.
        await load(admin, "NB-1;Навушники Pro;;;1;так", CASE)

    embedder.while_computing = change
    await load(admin, HEADPHONES)
    await run_jobs()

    assert await has_vectors() == {"NB-1": True, "CH-1": True}
    assert {product["status"] for product in await products(admin)} == {"ready"}
    assert "Навушники Pro" in embedder.texts


async def test_vector_saved_during_the_import_does_not_break_it(
    admin: AsyncClient,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await load(admin, HEADPHONES)
    read_products = repository.get_all_by_sku
    background: list[asyncio.Task[None]] = []

    async def save_old_vector(product: Product) -> None:
        async with session_factory() as session:
            await repository.save_vector(
                session,
                product.tenant_id,
                product.id,
                text_hash=product.text_hash,
                vector=[1.0] * EMBEDDING_SIZE,
                model="old",
            )
            await session.commit()

    async def read_while_worker_saves(session: AsyncSession, tenant_id: UUID) -> dict[str, Product]:
        found = await read_products(session, tenant_id)
        # Воркер саме закінчив рахувати стару назву.
        background.append(asyncio.create_task(save_old_vector(found["NB-1"])))
        await asyncio.wait(background, timeout=0.3)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(repository, "get_all_by_sku", read_while_worker_saves)
        answer = await load(admin, "NB-1;Навушники Pro;;;1;так")
    await asyncio.gather(*background)

    assert answer == result(updated=1)
    assert await has_vectors() == {"NB-1": False}
    await run_jobs()
    assert embedder.texts == ["Навушники Pro"]
    assert await has_vectors() == {"NB-1": True}


async def test_product_deleted_during_the_import_does_not_break_it(
    admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await load(admin, HEADPHONES)
    [product] = await products(admin)
    read_products = repository.get_all_by_sku
    background: list[asyncio.Task[Response]] = []

    async def read_while_someone_deletes(
        session: AsyncSession, tenant_id: UUID
    ) -> dict[str, Product]:
        found = await read_products(session, tenant_id)
        request = admin.delete(f"/catalog/products/{product['id']}")
        background.append(asyncio.create_task(request))
        await asyncio.wait(background, timeout=0.3)
        return found

    monkeypatch.setattr(repository, "get_all_by_sku", read_while_someone_deletes)

    assert await load(admin, "NB-1;Навушники;;;1;так") == result(updated=1)
    assert (await background[0]).status_code == 204
    assert await products(admin) == []


async def test_one_bad_product_does_not_stop_the_others(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "Навушники"
    await load(admin, HEADPHONES, CASE)
    await change_jobs(f"attempts = {MAX_RETRIES}")

    await run_jobs()

    statuses = {sku: product["status"] for sku, product in (await by_sku(admin)).items()}
    assert statuses == {"NB-1": "failed", "CH-1": "ready"}


async def test_only_the_product_that_broke_the_model_fails(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await load(admin, HEADPHONES)
    await run_jobs()

    async def rename_first() -> None:
        # Навушники знову чекають на вектор і стоять у списку перед чохлом.
        await load(admin, "NB-1;Навушники Pro;;;1;так")

    embedder.broken_word = "Чохол"
    embedder.while_computing = rename_first
    await load(admin, CASE)
    await change_jobs(f"attempts = {MAX_RETRIES}")
    await run_jobs()

    statuses = {sku: product["status"] for sku, product in (await by_sku(admin)).items()}
    assert statuses == {"NB-1": "ready", "CH-1": "failed"}


async def test_product_fixed_during_the_last_attempt_is_not_marked_as_failed(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    async def fix() -> None:
        await load(admin, "NB-1;Гарнітура;;;1;так")

    embedder.broken_word = "Навушники"
    embedder.while_computing = fix
    await load(admin, HEADPHONES)
    await change_jobs(f"attempts = {MAX_RETRIES}")
    await run_jobs()

    [product] = await products(admin)
    assert (product["name"], product["status"]) == ("Гарнітура", "ready")


async def test_product_that_kills_the_worker_is_skipped(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await load(admin, HEADPHONES, CASE)
    # Стільки спроб буває, лише коли воркер щоразу гинув і нічого не записав.
    await change_jobs(f"attempts = {MAX_RETRIES + 1}")
    await run_jobs()

    statuses = {sku: product["status"] for sku, product in (await by_sku(admin)).items()}
    assert statuses == {"NB-1": "failed", "CH-1": "ready"}
    assert HEADPHONES_TEXT not in embedder.texts


async def test_failure_outside_the_model_blames_no_product(
    admin: AsyncClient, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_vector = repository.save_vector
    failures = ["база зникла"]

    async def save_or_fail(*args: Any, **kwargs: Any) -> None:
        if failures:
            raise RuntimeError(failures.pop())
        await save_vector(*args, **kwargs)

    monkeypatch.setattr(repository, "save_vector", save_or_fail)
    await load(admin, HEADPHONES)
    await change_jobs(f"attempts = {MAX_RETRIES}")
    await run_jobs()

    assert [product["status"] for product in await products(admin)] == ["ready"]


async def test_failed_products_are_processed_after_the_next_import(
    admin: AsyncClient, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    embedder.broken_word = "Чохол"
    await load(admin, HEADPHONES, CASE)
    await change_jobs(f"attempts = {MAX_RETRIES}")
    await run_jobs()
    assert {sku: product["status"] for sku, product in (await by_sku(admin)).items()} == {
        "NB-1": "ready",
        "CH-1": "failed",
    }

    embedder.broken_word = None
    await load(admin, HEADPHONES, CASE)
    await run_jobs()

    assert await has_vectors() == {"NB-1": True, "CH-1": True}
    assert embedder.texts.count(HEADPHONES_TEXT) == 1


async def test_simultaneous_imports_do_not_mix(admin: AsyncClient) -> None:
    async with session_factory() as session:
        tenant_id = await session.scalar(text("SELECT id FROM tenants"))
        assert await repository.try_lock_catalog(session, tenant_id)

        response = await send(admin, HEADPHONES)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "import_in_progress"

    answers = await asyncio.gather(*[send(admin, HEADPHONES, CASE) for _ in range(5)])
    assert {answer.status_code for answer in answers} <= {200, 409}
    assert len(await products(admin)) == 2


@dataclass
class SlowReading:
    """Перший файл читається, поки не дозволить тест. Решта читаються як завжди."""

    started: Event
    finish: Event


@pytest.fixture
def slow_reading(monkeypatch: pytest.MonkeyPatch) -> Iterator[SlowReading]:
    reading = SlowReading(Event(), Event())

    def slow_read(content: bytes, *, max_rows: int) -> PriceList:
        if not reading.started.is_set():
            reading.started.set()
            reading.finish.wait(timeout=5)
        return read_price_list(content, max_rows=max_rows)

    with ThreadPoolExecutor() as threads:
        monkeypatch.setattr(price_list_reader, "_get_processes", lambda: threads)
        monkeypatch.setattr(price_list_reader, "read_price_list", slow_read)
        yield reading
        reading.finish.set()


async def test_one_business_reads_one_file_at_a_time(
    admin: AsyncClient, other_admin: AsyncClient, slow_reading: SlowReading
) -> None:
    first = asyncio.create_task(send(admin, HEADPHONES))
    await asyncio.to_thread(slow_reading.started.wait, 5)

    second = await send(admin, CASE)
    # Інший бізнес не чекає, поки дочитається чужий файл.
    other = await send(other_admin, HEADPHONES)
    assert not first.done()
    slow_reading.finish.set()

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "import_in_progress"
    assert (other.status_code, (await first).status_code) == (200, 200)
    assert (await send(admin, CASE)).status_code == 200


async def test_too_many_files_at_once_are_refused(
    admin: AsyncClient,
    other_admin: AsyncClient,
    slow_reading: SlowReading,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(price_list_reader, "MAX_FILES", 1)
    first = asyncio.create_task(send(admin, HEADPHONES))
    await asyncio.to_thread(slow_reading.started.wait, 5)

    refused = await send(other_admin, HEADPHONES)
    slow_reading.finish.set()

    assert refused.status_code == 503
    assert (await first).status_code == 200
    assert (await send(other_admin, HEADPHONES)).status_code == 200


async def test_closed_connection_does_not_block_the_next_import(
    admin: AsyncClient, slow_reading: SlowReading
) -> None:
    first = asyncio.create_task(send(admin, HEADPHONES))
    await asyncio.to_thread(slow_reading.started.wait, 5)
    first.cancel()
    await asyncio.wait([first])

    # Файл іще читається, тому місце зайняте.
    assert (await send(admin, CASE)).status_code == 409
    slow_reading.finish.set()

    async with asyncio.timeout(5):
        # Коли саме звільниться місце, знає лише потік читання, тому питаємо знову.
        while (await send(admin, CASE)).status_code != 200:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_bad_file_does_not_block_the_next_import(admin: AsyncClient) -> None:
    assert (await send(admin, "A;1", header="Артикул;Ціна")).status_code == 400

    assert await load(admin, HEADPHONES) == result(created=1)


def crash(content: bytes, *, max_rows: int) -> PriceList:
    os._exit(1)


async def test_crash_while_reading_does_not_stop_later_imports(
    admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(price_list_reader, "read_price_list", crash)
        assert (await send(admin, HEADPHONES)).status_code == 503

    assert await load(admin, HEADPHONES) == result(created=1)


async def test_deleted_product_is_gone(
    admin: AsyncClient, jobs: Jobs, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    await load(admin, HEADPHONES)
    [product] = await products(admin)

    async def delete() -> None:
        response = await admin.delete(f"/catalog/products/{product['id']}")
        assert response.status_code == 204

    embedder.while_computing = delete
    await run_jobs()

    assert await products(admin) == []
    assert await jobs() == [("ingestion", "succeeded")]
    assert (await admin.delete(f"/catalog/products/{product['id']}")).status_code == 404


async def test_businesses_with_the_same_sku_do_not_meet(
    admin: AsyncClient, other_admin: AsyncClient, run_jobs: RunJobs
) -> None:
    await load(admin, HEADPHONES)
    await load(other_admin, "NB-1;Букет;;;500;так")
    await run_jobs()

    [mine], [other] = await products(admin), await products(other_admin)

    assert (mine["name"], other["name"]) == ("Навушники", "Букет")
    assert (await other_admin.delete(f"/catalog/products/{mine['id']}")).status_code == 404
    assert await products(admin) == [mine]


async def test_only_admin_manages_the_catalog(app: FastAPI, manager: AsyncClient) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as stranger:
        assert (await send(stranger, HEADPHONES)).status_code == 401

    assert (await send(manager, HEADPHONES)).status_code == 403
    assert (await manager.get("/catalog/products")).status_code == 403
    assert (await manager.delete(f"/catalog/products/{uuid4()}")).status_code == 403


async def test_list_is_given_in_pages(admin: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    await load(admin, *[f"A{number};Товар;;;1;так" for number in range(3)])
    everything = await products(admin)
    monkeypatch.setattr(service, "PRODUCTS_PAGE", 2)

    first = await products(admin)
    page = await admin.get("/catalog/products", params={"after": first[-1]["id"]})

    assert first + page.json() == everything
    assert len(first) == 2


async def test_database_itself_refuses_two_products_with_one_sku(admin: AsyncClient) -> None:
    await load(admin, HEADPHONES)

    async with engine.connect() as connection:
        columns = "tenant_id, sku, name, category, description, in_stock, text_hash, status"
        copy = f"INSERT INTO products ({columns}) SELECT {columns} FROM products"  # noqa: S608
        with pytest.raises(IntegrityError, match="uq_products_tenant_id_sku"):
            await connection.execute(text(copy))
