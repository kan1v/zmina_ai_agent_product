from time import perf_counter

import pytest

from app.modules.knowledge.chunking import OVERLAP, SIZE, split_text


def sentences(count: int) -> str:
    return " ".join(f"Речення номер {number} про доставку." for number in range(count))


def test_short_text_is_one_chunk() -> None:
    assert split_text("Доставка — 80 ₴.\n\nОплата карткою.") == [
        "Доставка — 80 ₴.\n\nОплата карткою."
    ]


def test_long_text_is_cut_between_sentences_and_nothing_is_lost() -> None:
    chunks = split_text(sentences(300))

    assert len(chunks) > 5
    for chunk in chunks:
        assert len(chunk) <= SIZE
        assert chunk.startswith("Речення") and chunk.endswith("доставку.")
    together = " ".join(chunks)
    assert all(f"номер {number} " in together for number in range(300))


def test_neighbours_share_the_last_sentences() -> None:
    first, second, *_ = split_text(sentences(300))

    shared = second[: second.index("доставку.") + len("доставку.")]
    assert shared in first[-OVERLAP:]


def test_paragraph_is_not_torn_when_it_fits() -> None:
    paragraphs = [f"{number}. " + "слово " * 120 + "кінець." for number in range(4)]

    chunks = split_text("\n\n".join(paragraphs))

    assert all(any(paragraph in chunk for chunk in chunks) for paragraph in paragraphs)


@pytest.mark.parametrize("text", ["а" * 5000, "слово " * 1000, "рядок\n" * 1000])
def test_text_without_sentences_is_still_cut(text: str) -> None:
    chunks = split_text(text)

    assert all(0 < len(chunk) <= SIZE for chunk in chunks)
    assert sum(map(len, chunks)) >= len(text.strip()) - len(chunks)


def test_empty_text_has_no_chunks() -> None:
    assert split_text(" \n ") == []


@pytest.mark.parametrize("piece", ["\n", " ", ".", "а", ". ", "а\n\n"])
def test_strange_text_does_not_hang(piece: str) -> None:
    started = perf_counter()

    split_text(piece * (500_000 // len(piece)))

    assert perf_counter() - started < 3
