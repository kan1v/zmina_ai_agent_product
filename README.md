# Зміна

Платформа ШІ-асистентів для бізнесу. Агент відповідає клієнтам у Telegram за матеріалами бізнесу, а складні діалоги передає менеджеру.

Проєкт у розробці. Готово: каркас бекенду, акаунти й команда (етапи 0 і 1).

- [Що будуємо](docs/SPEC.md)
- [Архітектура](docs/specs/2026-12-22-architecture.md)
- [План бекенду](docs/plans/2026-12-22-backend-roadmap.md)

## Запуск
Потрібен Docker.

1. Скопіюйте налаштування і впишіть у `.env` будь-який `POSTGRES_PASSWORD`:
   ```bash
   cp .env.example .env
   ```
2. Запустіть базу, міграції, API і воркер:
   ```bash
   docker compose up --build
   ```
3. Відкрийте http://localhost:8000/docs.

## Тести
Потрібні `uv` і запущена база. Тести створюють окрему базу `zmina_test`, робочі дані не чіпають.

```bash
docker compose up -d --wait db
```
```bash
cd backend && uv run pytest
```
Перевірка стилю й типів:
```bash
cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy
```
