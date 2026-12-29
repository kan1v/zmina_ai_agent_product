from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select

from app import worker
from app.core.db import session_factory
from app.core.queue import Queue
from app.integrations.website import Website
from app.modules.knowledge import service, site_reading
from app.modules.knowledge.models import Chunk, Document, DocumentFailure, SitePage
from app.modules.knowledge.site_reading import without_repeats
from tests.conftest import Jobs
from tests.integrations.internet import Internet, Reply, moved
from tests.modules.conftest import FakeEmbedder, RunJobs, change_jobs

SITE = "http://navushnyk.ua"
type Pages = dict[str, str | Reply]

SHOP: Pages = {
    "/": '<h1>Навушник</h1><a href="/dostavka">Доставка</a><a href="/kontakty">Контакти</a>',
    "/dostavka": '<p>Новою поштою, 80 ₴.</p><a href="/">Головна</a>',
    "/kontakty": "<p>Полтава, вул. Соборна, 5</p>",
}


@pytest.fixture(autouse=True)
def without_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site_reading, "PAUSE_SECONDS", 0)


async def send(client: AsyncClient, url: str = SITE) -> Response:
    return await client.post("/knowledge/sites", json={"url": url})


async def add(client: AsyncClient, url: str = SITE) -> dict[str, Any]:
    response = await send(client, url)
    assert response.status_code == 201, response.text
    site: dict[str, Any] = response.json()
    return site


async def documents(client: AsyncClient) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = (await client.get("/knowledge/documents")).json()
    return result


async def chunks() -> list[tuple[str | None, str]]:
    async with session_factory() as session:
        query = select(Chunk.url, Chunk.text).order_by(Chunk.document_id, Chunk.position)
        return [(row.url, row.text) for row in await session.execute(query)]


async def saved_pages() -> int:
    async with session_factory() as session:
        return await session.scalar(select(func.count()).select_from(SitePage)) or 0


async def test_site_becomes_chunks_that_remember_their_page(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    internet.add("navushnyk.ua", SHOP)

    created = await add(admin)
    assert created == {
        "id": created["id"],
        "name": "navushnyk.ua",
        "url": f"{SITE}/",
        "pages": 0,
        "size": 0,
        "status": "processing",
        "failure": None,
        "failure_message": None,
    }
    assert internet.requests == []

    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["pages"], site["size"] > 0) == ("ready", 3, True)
    assert await chunks() == [
        (f"{SITE}/", "Навушник\n\nДоставкаКонтакти"),
        (f"{SITE}/dostavka", "Новою поштою, 80 ₴.\n\nГоловна"),
        (f"{SITE}/kontakty", "Полтава, вул. Соборна, 5"),
    ]
    assert len(embedder.texts) == 3
    assert await saved_pages() == 0
    assert len(internet.requests) == len(set(internet.requests))


async def test_file_has_no_address(admin: AsyncClient, run_jobs: RunJobs) -> None:
    await admin.post("/knowledge/documents", files={"file": ("a.txt", b"text")})
    await run_jobs()

    [document] = await documents(admin)
    assert (document["url"], document["pages"]) == (None, None)
    assert await chunks() == [(None, "text")]


async def test_address_without_https_is_accepted(admin: AsyncClient) -> None:
    site = await add(admin, "  Навушник.укр ")

    assert site["url"].startswith("https://xn--")
    assert site["name"] == "навушник.укр"


@pytest.mark.parametrize(
    "url", ["", "localhost:5432", "http://127.0.0.1/", "http://[::1]/", "file:///etc/passwd", None]
)
async def test_wrong_address_is_refused_at_once(
    admin: AsyncClient, jobs: Jobs, url: str | None
) -> None:
    response = await admin.post("/knowledge/sites", json={"url": url})

    assert response.status_code == 422
    assert [field["field"] for field in response.json()["error"]["fields"]] == ["url"]
    assert await jobs() == []


@pytest.mark.parametrize(
    ("page", "failure"),
    [
        (Reply(status=404), DocumentFailure.SITE_UNAVAILABLE),
        (moved("https://facebook.com/navushnyk"), DocumentFailure.SITE_MOVED),
        (moved("http://127.0.0.1:5432/"), DocumentFailure.SITE_MOVED),
        (Reply("<div id=root></div>"), DocumentFailure.SITE_EMPTY),
        (Reply("<p>...</p>"), DocumentFailure.SITE_EMPTY),
    ],
)
async def test_unreadable_site_shows_the_reason_at_once(
    admin: AsyncClient,
    internet: Internet,
    jobs: Jobs,
    run_jobs: RunJobs,
    page: Reply,
    failure: DocumentFailure,
) -> None:
    internet.add("navushnyk.ua", {"/": page})
    await add(admin)

    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["failure"]) == ("failed", failure)
    assert site["failure_message"]
    assert await jobs() == [("ingestion", "succeeded")]
    assert await saved_pages() == 0
    assert await chunks() == []


async def test_internal_site_looks_like_an_unavailable_one(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    internet.add("evil.ua", {"/": "таємниця"}, ip="172.18.0.2")
    await add(admin, "http://evil.ua")
    await add(admin, "http://nemaye.ua")

    await run_jobs()

    first, second = await documents(admin)
    assert first["failure"] == second["failure"] == "site_unavailable"
    assert internet.connections == []


async def test_site_can_forbid_reading(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    internet.add("navushnyk.ua", SHOP | {"/robots.txt": "User-agent: *\nDisallow: /"})
    await add(admin)

    await run_jobs()

    assert (await documents(admin))[0]["failure"] == "site_forbidden"
    assert internet.requests == ["navushnyk.ua/robots.txt"]


async def test_bad_page_does_not_stop_the_rest(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    internet.add("navushnyk.ua", SHOP | {"/dostavka": Reply(status=500)})
    await add(admin)

    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["pages"]) == ("ready", 2)
    assert [url for url, _ in await chunks()] == [f"{SITE}/", f"{SITE}/kontakty"]


async def test_page_reached_by_two_addresses_is_kept_once(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    internet.add(
        "navushnyk.ua",
        {
            "/": '<a href="/a">1</a><a href="/bb">2</a><a href="/bb?a=1">3</a>',
            "/a": moved("/bb"),
            "/bb": "<p>Оплата</p>",
            "/bb?a=1": "<p>Оплата</p>",
        },
    )
    await add(admin)

    await run_jobs()

    assert await chunks() == [(f"{SITE}/", "123"), (f"{SITE}/bb", "Оплата")]
    assert internet.requests.count("navushnyk.ua/bb") == 1


async def test_endless_site_stops_at_the_limit(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_reading, "MAX_PAGES", 5)
    pages: Pages = {"/": '<a href="/1">далі</a>'}
    for number in range(1, 50):
        pages[f"/{number}"] = f'<p>Сторінка {number}</p><a href="/{number + 1}">далі</a>'
    internet.add("navushnyk.ua", pages)
    await add(admin)

    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["pages"]) == ("ready", 5)
    assert len(internet.requests) == 6  # і robots.txt


async def test_broken_links_do_not_take_the_place_of_good_pages(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_reading, "MAX_PAGES", 4)
    broken = [f"/{number}" for number in range(3)]
    pages: Pages = {f"/dobra-{number}": f"Текст {number}" for number in range(5)}
    pages["/"] = "".join(f'<a href="{path}">{path}</a>' for path in [*broken, *pages])
    internet.add("navushnyk.ua", pages)
    await add(admin)

    await run_jobs()

    assert (await documents(admin))[0]["pages"] == 4


async def test_site_of_broken_links_is_not_read_forever(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_reading, "MAX_PAGES", 4)
    links = "".join(f'<a href="/{number}">{number}</a>' for number in range(50))
    internet.add("navushnyk.ua", {"/": links})
    await add(admin)

    await run_jobs()

    assert (await documents(admin))[0]["status"] == "ready"
    assert len(internet.requests) == 9  # удвічі більше за ліміт і robots.txt


async def test_number_of_remembered_links_is_limited(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_reading, "MAX_FOUND", 10)
    pages: Pages = {f"/{n}": f"Текст {n}" for n in range(100)}
    pages["/"] = "".join(f'<a href="{path}">{path}</a>' for path in pages)
    internet.add("navushnyk.ua", pages)
    await add(admin)

    await run_jobs()

    assert (await documents(admin))[0]["pages"] == 10


async def test_menu_is_removed_even_when_many_pages_stay_unread(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_reading, "MAX_PAGES", 4)
    pages: Pages = {f"/{n}": f"<div>Каталог</div><p>Текст {n}</p>" for n in range(1, 30)}
    links = "".join(f'<a href="{path}"></a>' for path in pages)
    internet.add("navushnyk.ua", pages | {"/": f"<div>Каталог</div><p>Вітаємо</p>{links}"})
    await add(admin)

    await run_jobs()

    assert [text for _, text in await chunks()] == [
        "Каталог\n\nВітаємо",
        "Текст 1",
        "Текст 2",
        "Текст 3",
    ]


async def test_long_site_stops_when_there_is_enough_text(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(site_reading, "MAX_CHARS", 1500)
    pages: Pages = {f"/{n}": f"{n} " + "слово " * 170 for n in range(1, 9)}
    pages["/"] = "".join(f'<a href="{path}">{path}</a>' for path in pages)
    internet.add("navushnyk.ua", pages)
    await add(admin)

    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["pages"]) == ("ready", 3)


async def test_big_site_is_read_in_turns_with_others(
    admin: AsyncClient,
    other_admin: AsyncClient,
    internet: Internet,
    run_jobs: RunJobs,
    embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(worker.CONCURRENCY, Queue.INGESTION, 1)
    monkeypatch.setattr(site_reading, "SECONDS_PER_TURN", 0)
    internet.add("navushnyk.ua", SHOP)
    await add(admin)
    await other_admin.post("/knowledge/documents", files={"file": ("a.txt", "Квіти".encode())})

    await run_jobs()

    assert embedder.texts[0] == "Квіти"
    assert [document["status"] for document in await documents(admin)] == ["ready"]
    assert len(await chunks()) == 4
    # Кожен підхід заново питає правила, але жодну сторінку не читає двічі.
    pages = [address for address in internet.requests if not address.endswith("robots.txt")]
    assert sorted(pages) == [f"navushnyk.ua{path}" for path in sorted(SHOP)]


async def test_reading_continues_after_a_crash(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    internet.add("navushnyk.ua", SHOP)
    read = Website.read

    async def crash_on_contacts(self: Website, url: str) -> Any:
        if url.endswith("/kontakty"):
            raise RuntimeError("наша помилка")
        return await read(self, url)

    monkeypatch.setattr(Website, "read", crash_on_contacts)
    await add(admin)
    await run_jobs()
    [site] = await documents(admin)
    assert (site["status"], site["pages"]) == ("processing", 2)

    monkeypatch.setattr(Website, "read", read)
    await change_jobs("scheduled_at = now()")
    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["pages"]) == ("ready", 3)
    assert len(await chunks()) == 3
    assert internet.requests.count("navushnyk.ua/dostavka") == 1


async def test_our_own_failure_leaves_nothing_half_done(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, embedder: FakeEmbedder
) -> None:
    internet.add("navushnyk.ua", SHOP)
    embedder.broken_word = "Полтава"
    await add(admin)
    await run_jobs()
    await change_jobs("scheduled_at = now(), attempts = 4")
    await run_jobs()

    [site] = await documents(admin)
    assert (site["status"], site["failure"]) == ("failed", "internal")
    assert await chunks() == []


async def test_site_deleted_while_a_page_is_read_leaves_nothing(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    internet.add("navushnyk.ua", SHOP)
    site = await add(admin)
    read = Website.read

    async def delete_meanwhile(self: Website, url: str) -> Any:
        page = await read(self, url)
        await admin.delete(f"/knowledge/documents/{site['id']}")
        return page

    monkeypatch.setattr(Website, "read", delete_meanwhile)

    await run_jobs()

    assert await documents(admin) == []
    assert (await saved_pages(), await chunks()) == (0, [])
    assert len(internet.requests) == 2


async def test_same_site_is_not_added_twice(
    admin: AsyncClient, other_admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    await add(admin)

    response = await send(admin, "https://www.navushnyk.ua/dostavka")
    assert (response.status_code, response.json()["error"]["code"]) == (409, "site_exists")
    await add(other_admin)

    # Невдалу спробу можна повторити.
    await run_jobs()
    assert (await documents(admin))[0]["status"] == "failed"
    internet.add("navushnyk.ua", SHOP)
    await add(admin)
    await run_jobs()
    assert [site["status"] for site in await documents(admin)] == ["ready"]


async def test_sites_and_files_share_one_limit(
    admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_DOCUMENTS", 1)
    await add(admin)

    response = await send(admin, "http://inshyi.ua")

    assert (response.status_code, response.json()["error"]["code"]) == (409, "documents_limit")


async def test_one_site_cannot_be_read_over_and_over(
    admin: AsyncClient, other_admin: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Інакше через нас можна було б без упину навантажувати чужий сайт."""
    monkeypatch.setattr(service, "ADD_SITE_LIMIT", replace(service.ADD_SITE_LIMIT, attempts=2))
    for _ in range(2):
        site = await add(admin)
        await admin.delete(f"/knowledge/documents/{site['id']}")

    assert (await send(admin)).status_code == 429
    assert (await send(other_admin)).status_code == 201


async def test_business_cannot_touch_a_site_of_another(
    admin: AsyncClient, other_admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    internet.add("navushnyk.ua", SHOP)
    site = await add(admin)
    await run_jobs()

    assert await documents(other_admin) == []
    deleted = await other_admin.delete(f"/knowledge/documents/{site['id']}")
    assert deleted.status_code == 404
    assert len(await chunks()) == 3


async def test_job_with_a_foreign_business_reads_nothing(
    admin: AsyncClient, internet: Internet
) -> None:
    internet.add("navushnyk.ua", SHOP)
    site = await add(admin)

    async with session_factory() as session:
        await service.process_document(session, uuid4(), site["id"])

    assert internet.requests == []


async def test_only_admin_adds_sites(app: FastAPI, manager: AsyncClient) -> None:
    assert (await send(manager)).status_code == 403
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as stranger:
        assert (await send(stranger)).status_code == 401


async def test_second_run_of_a_finished_site_changes_nothing(
    admin: AsyncClient, internet: Internet, run_jobs: RunJobs
) -> None:
    internet.add("navushnyk.ua", SHOP)
    await add(admin)
    await run_jobs()
    requests = len(internet.requests)

    await change_jobs("status = 'todo', attempts = 1")
    await run_jobs()

    assert len(await chunks()) == 3
    assert len(internet.requests) == requests
    async with session_factory() as session:
        assert await session.scalar(select(Document.pages)) == 3


def test_menu_and_footer_are_kept_only_once() -> None:
    menu, footer = "Каталог\nДоставка", "Тел. 044 123 45 67\n\n9:00–18:00"
    pages = [f"{menu}\n\nТекст {number}\nЦіна: 5 ₴\n\n{footer}" for number in range(4)]

    cleaned = without_repeats([*pages, "Ціна: 5 ₴\nІнше"])

    assert cleaned == [
        pages[0],
        "Текст 1",
        "Текст 2",
        "Текст 3",
        "Інше",
    ]


def test_repeats_on_a_small_site_or_a_few_pages_stay() -> None:
    assert without_repeats(["Доставка\nА", "Доставка\nБ"]) == ["Доставка\nА", "Доставка\nБ"]
    pages = ["Так\nА", "Так\nБ", "В", "Г", "Ґ"]
    assert without_repeats(pages) == pages


def test_page_of_one_line_does_not_remove_this_line_from_others() -> None:
    pages = ["Доставка безкоштовна", "Акція\nДоставка безкоштовна", "В", "Г"]

    assert without_repeats(pages) == pages


def test_copy_of_a_page_is_dropped() -> None:
    assert without_repeats(["А", "Б", "А"]) == ["А", "Б", ""]
