import asyncio
import re
import sys
from asyncio.subprocess import Process
from typing import Any

import pytest
from structlog.testing import capture_logs

from app.integrations import text_extraction
from app.integrations.text_extraction import ExtractionError, Limits, Problem, extract_text
from tests.integrations import files

LIMITS = Limits(seconds=30, memory_mb=512, max_chars=1000)
TEXT = "Їжак ґаздує: доставка — 80 ₴."


def run_instead(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """Замість розбору файлу окремий процес виконає цей код."""
    monkeypatch.setattr(text_extraction, "PARSER", (sys.executable, "-c", code))


@pytest.mark.parametrize(
    "content",
    [
        TEXT.encode(),
        TEXT.encode("utf-8-sig"),
        TEXT.encode("utf-16"),
        files.word(TEXT),
    ],
)
async def test_text_is_read_whatever_the_encoding(content: bytes) -> None:
    assert await extract_text(content, LIMITS) == TEXT


async def test_text_saved_by_old_windows_programs_is_read() -> None:
    assert await extract_text("Їжак, ґанок, Європа".encode("cp1251"), LIMITS) == (
        "Їжак, ґанок, Європа"
    )


@pytest.mark.parametrize("protect", [False, True])
async def test_ukrainian_pdf_is_read(protect: bool) -> None:
    content = files.pdf("Доставка в Полтаву", "Новою поштою, 80 грн")

    text = await extract_text(files.locked_for_editing(content) if protect else content, LIMITS)

    assert text == "Доставка в Полтаву\nНовою поштою, 80 грн"


async def test_word_table_stays_in_its_place() -> None:
    content = files.word(
        "Ціни:", table=[["Місто", "Ціна"], ["Київ", "90 ₴"]], after="Оплата карткою."
    )

    assert await extract_text(content, LIMITS) == (
        "Ціни:\n\nМісто | Ціна\nКиїв | 90 ₴\n\nОплата карткою."
    )


def run(text: str) -> str:
    return f"<w:r><w:t>{text}</w:t></w:r>"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(
            f"<w:p>{run('Доставка ')}<w:ins w:id='1' w:author='О'>{run('90 ₴')}</w:ins>"
            "<w:del w:id='2' w:author='О'><w:r><w:delText>80 ₴</w:delText></w:r></w:del></w:p>",
            "Доставка 90 ₴",
            id="правки: нове лишається, видалене ні",
        ),
        pytest.param(
            f"<w:p><w:moveFrom w:id='1' w:author='О'>{run('Адреса')}</w:moveFrom></w:p>"
            f"<w:p><w:moveTo w:id='2' w:author='О'>{run('Адреса')}</w:moveTo></w:p>",
            "Адреса",
            id="переміщений текст не повторюється",
        ),
        pytest.param(
            f"<w:sdt><w:sdtContent><w:p>{run('Умови')}</w:p></w:sdtContent></w:sdt>"
            f"<w:p><w:sdt><w:sdtContent>{run('Київ')}</w:sdtContent></w:sdt></w:p>",
            "Умови\n\nКиїв",
            id="поля шаблону",
        ),
        pytest.param(
            f"<w:p><w:r><mc:AlternateContent><mc:Choice Requires='wps'><w:txbxContent>"
            f"<w:p>{run('Знижка 10%')}</w:p></w:txbxContent></mc:Choice><mc:Fallback>"
            f"<w:p>{run('Знижка 10%')}</w:p></mc:Fallback></mc:AlternateContent></w:r></w:p>",
            "Знижка 10%",
            id="напис поверх сторінки",
        ),
        pytest.param(
            "<w:p><w:pPr><w:tabs><w:tab w:val='left' w:pos='1'/></w:tabs></w:pPr>"
            "<w:r><w:t>Тел.</w:t><w:tab/><w:t>044</w:t><w:br/><w:t>Київ</w:t></w:r></w:p>",
            "Тел. 044\nКиїв",
            id="табуляція і перенос",
        ),
        pytest.param(
            "<w:tbl><w:tr><w:tc><w:tcPr><w:vMerge w:val='restart'/></w:tcPr>"
            f"<w:p>{run('Чохли')}</w:p></w:tc><w:tc><w:p>{run('200 ₴')}</w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc>"
            f"<w:tc><w:p>{run('300 ₴')}</w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:tcPr><w:gridSpan w:val='2'/></w:tcPr>"
            f"<w:p>{run('Усе в наявності')}</w:p></w:tc></w:tr></w:tbl>",
            "Чохли | 200 ₴\nЧохли | 300 ₴\nУсе в наявності",
            id="об'єднані клітинки",
        ),
        pytest.param(
            f"<w:tbl><w:tr><w:tc><w:p>{run('90 ₴')}</w:p></w:tc></w:tr>"
            "<w:tr><w:trPr><w:del w:id='1' w:author='О'/></w:trPr>"
            f"<w:tc><w:p>{run('80 ₴')}</w:p></w:tc></w:tr></w:tbl>",
            "90 ₴",
            id="видалений рядок таблиці",
        ),
        pytest.param(
            f"<w:tbl><w:tr><w:tc><w:p>{run('Назва')}</w:p></w:tc></w:tr>"
            "<w:tr><w:trPr><w:del w:id='1' w:author='О'/></w:trPr><w:tc><w:tcPr>"
            f"<w:vMerge w:val='restart'/></w:tcPr><w:p>{run('Чохли')}</w:p></w:tc></w:tr>"
            "<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc></w:tr></w:tbl>",
            "Назва",
            id="об'єднання почалося у видаленому рядку",
        ),
        pytest.param(
            "<w:tbl><w:tr><w:tc><w:tcPr><w:vMerge w:val='restart'/></w:tcPr>"
            f"<w:p>{run('Чохли')}</w:p></w:tc></w:tr>"
            "<w:tr><w:trPr><w:del w:id='1' w:author='О'/></w:trPr>"
            "<w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc></w:tr>"
            "<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p/></w:tc></w:tr></w:tbl>",
            "Чохли\nЧохли",
            id="видалений рядок усередині об'єднання",
        ),
    ],
)
async def test_nothing_visible_in_word_is_lost_or_repeated(body: str, expected: str) -> None:
    assert await extract_text(files.word_xml(body), LIMITS) == expected


async def test_text_is_cleaned() -> None:
    messy = "\u202eЦіна:   80\t₴ \r\n\r\n\r\n\r\nПере\u00adнос  "

    assert await extract_text(messy.encode(), LIMITS) == "Ціна: 80 ₴\n\nПеренос"


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (files.scan(password="секрет"), Problem.PASSWORD),
        (files.LOCKED_WORD, Problem.PASSWORD),
        (files.scan(), Problem.NO_TEXT),
        (files.word(""), Problem.NO_TEXT),
        (b"", Problem.NO_TEXT),
        (b" \n ... ", Problem.NO_TEXT),
        (b"%PDF-1.7 \x00\x01", Problem.BROKEN),
        (files.word(TEXT)[:-200], Problem.BROKEN),
        (files.archive("word/document.xml"), Problem.BROKEN),
        (files.OLD_OFFICE, Problem.UNSUPPORTED),
        (files.archive("xl/workbook.xml"), Problem.UNSUPPORTED),
        (files.JPEG, Problem.UNSUPPORTED),
        (files.archive("word/document.xml", megabytes=300), Problem.TOO_HEAVY),
        (files.with_false_size(files.archive("word/document.xml", megabytes=300)), Problem.BROKEN),
        (("слово " * 200).encode(), Problem.TOO_LONG),
        (files.word(*["слово " * 50] * 5), Problem.TOO_LONG),
        (files.pdf(*["слово " * 50] * 5), Problem.TOO_LONG),
    ],
)
async def test_bad_file_gives_its_reason(content: bytes, problem: Problem) -> None:
    with pytest.raises(ExtractionError) as error:
        await extract_text(content, LIMITS)

    assert error.value.problem == problem


async def test_log_shows_where_parsing_failed_but_not_the_text() -> None:
    with capture_logs() as logs, pytest.raises(ExtractionError):
        await extract_text(files.archive("word/document.xml"), LIMITS)

    [entry] = logs
    assert (entry["event"], entry["problem"]) == ("file_rejected", "broken")
    assert re.fullmatch(r"\w+ \w+\.py:\d+", entry["detail"])


async def test_log_does_not_trust_the_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    run_instead(monkeypatch, "import sys; print('broken'); print('я' * 100_000); sys.exit(3)")
    with capture_logs() as logs, pytest.raises(ExtractionError):
        await extract_text(b"", LIMITS)
    assert len(logs[0]["detail"]) == 200

    run_instead(monkeypatch, "import sys; print('вигадана причина'); sys.exit(3)")
    with capture_logs() as logs, pytest.raises(ValueError):
        await extract_text(b"", LIMITS)
    assert logs == []


async def test_endless_parsing_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    run_instead(monkeypatch, "import time; time.sleep(60)")

    async with asyncio.timeout(10):
        with pytest.raises(ExtractionError) as error:
            await extract_text(b"", Limits(seconds=1, memory_mb=512, max_chars=1000))

    assert error.value.problem == Problem.TOO_HEAVY


@pytest.mark.skipif(sys.platform != "linux", reason="пам'ять процесу обмежує лише Linux")
async def test_greedy_parsing_is_stopped() -> None:
    with pytest.raises(ExtractionError) as error:
        await extract_text(b"a" * 5_000_000, Limits(seconds=30, memory_mb=1, max_chars=1000))

    assert error.value.problem == Problem.TOO_HEAVY


async def test_cancelled_parsing_does_not_keep_running(monkeypatch: pytest.MonkeyPatch) -> None:
    started = asyncio.get_running_loop().create_future()
    start = asyncio.create_subprocess_exec

    async def remember(*args: Any, **kwargs: Any) -> Process:
        process = await start(*args, **kwargs)
        started.set_result(process)
        return process

    run_instead(monkeypatch, "import time; time.sleep(60)")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", remember)
    parsing = asyncio.create_task(extract_text(b"", LIMITS))
    async with asyncio.timeout(10):
        process = await started
        parsing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parsing

    assert process.returncode is not None


async def test_parser_does_not_see_our_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "таємниця")
    run_instead(monkeypatch, "import os; print('env:', *os.environ)")

    assert "POSTGRES" not in await extract_text(b"", LIMITS)


@pytest.mark.skipif(sys.platform != "linux", reason="такі дані про процеси показує лише Linux")
@pytest.mark.parametrize("file", ["environ", "mem"])
async def test_parser_cannot_look_into_our_process(
    monkeypatch: pytest.MonkeyPatch, file: str
) -> None:
    run_instead(
        monkeypatch,
        "import os\n"
        "try:\n"
        f"    open(f'/proc/{{os.getppid()}}/{file}', 'rb')\n"
        "    print('відкрито')\n"
        "except PermissionError:\n"
        "    print('закрито')",
    )

    assert await extract_text(b"", LIMITS) == "закрито\n"


async def test_our_own_mistake_is_not_blamed_on_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    run_instead(monkeypatch, "import no_such_library")

    with pytest.raises(RuntimeError):
        await extract_text(b"", LIMITS)
