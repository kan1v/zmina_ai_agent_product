from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.db import get_engine


async def test_health_reports_ok_when_database_answers(client: AsyncClient) -> None:
    response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_health_reports_503_when_database_is_down(app: FastAPI, client: AsyncClient) -> None:
    # На порту 1 нічого не слухає, тож з'єднання одразу відхиляється.
    dead_engine = create_async_engine("postgresql+psycopg://nobody@127.0.0.1:1/nothing")
    app.dependency_overrides[get_engine] = lambda: dead_engine

    response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unavailable"}
