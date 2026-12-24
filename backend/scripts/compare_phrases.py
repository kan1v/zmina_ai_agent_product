"""Показує, наскільки фрази схожі за змістом на першу. Щоб побачити вектори в дії.

Запуск: uv run python -m scripts.compare_phrases "Скільки коштує доставка?" "Ціна відправлення" …
"""

import asyncio
import sys

from app.integrations.embeddings import get_embedder

EXAMPLE = [
    "Скільки коштує доставка?",
    "Відправлення Новою поштою — 80 грн",
    "Самовивіз із магазину безкоштовний",
    "Ми працюємо з 9 до 18 без вихідних",
    "Навушники бездротові, чорні",
]


async def main(phrases: list[str]) -> None:
    embedder = get_embedder()
    question = await embedder.embed_query(phrases[0])
    vectors = await embedder.embed_documents(phrases[1:])

    # Довжина кожного вектора 1, тому сума добутків і є схожістю: 1 — той самий зміст.
    scores = [sum(a * b for a, b in zip(question, vector, strict=True)) for vector in vectors]
    print(phrases[0])
    for score, phrase in sorted(zip(scores, phrases[1:], strict=True), reverse=True):
        print(f"  {score:.2f}  {phrase}")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        sys.exit("Потрібні щонайменше дві фрази: запитання й те, з чим його порівняти.")
    asyncio.run(main(sys.argv[1:] or EXAMPLE))
