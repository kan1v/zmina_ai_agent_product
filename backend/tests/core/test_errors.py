from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from httpx import AsyncClient
from structlog.contextvars import merge_contextvars
from structlog.testing import capture_logs

from app.core.errors import ConflictError


async def test_unknown_address_returns_error_with_request_id(client: AsyncClient) -> None:
    response = await client.get("/nothing-here")

    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "code": "not_found",
            "message": "Не знайдено",
            "request_id": response.headers["X-Request-ID"],
        }
    }


async def test_invalid_body_names_the_fields_but_not_their_values(client: AsyncClient) -> None:
    response = await client.post("/dev/ping", json={"queue": "wrong"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["fields"] == [{"field": "queue", "code": "enum"}]
    assert "wrong" not in response.text


async def test_missing_body_is_named_too(client: AsyncClient) -> None:
    response = await client.post("/dev/ping")

    assert response.json()["error"]["fields"] == [{"field": "body", "code": "missing"}]


async def test_broken_json_is_reported_as_the_body(client: AsyncClient) -> None:
    response = await client.post(
        "/dev/ping", content='{"queue": ', headers={"Content-Type": "application/json"}
    )

    assert response.json()["error"]["fields"] == [{"field": "body", "code": "json_invalid"}]


async def test_expected_error_keeps_its_own_code_and_message(
    app: FastAPI, client: AsyncClient
) -> None:
    @app.get("/taken")
    async def taken() -> None:
        raise ConflictError("already_taken", "Діалог уже веде інший менеджер")

    response = await client.get("/taken")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_taken"
    assert response.json()["error"]["message"] == "Діалог уже веде інший менеджер"


async def test_unexpected_error_is_logged_but_hidden_from_the_user(
    app: FastAPI, client: AsyncClient
) -> None:
    @app.get("/broken")
    async def broken() -> None:
        raise RuntimeError("пароль від бази: 12345")

    with capture_logs(processors=[merge_contextvars]) as logs:
        response = await client.get("/broken")

    assert response.status_code == 500
    assert "12345" not in response.text
    assert response.json()["error"]["code"] == "internal_error"
    failure = next(entry for entry in logs if entry["event"] == "request_failed")
    assert failure["request_id"] == response.headers["X-Request-ID"]
    assert failure["exc_info"] is True


async def test_request_is_logged_even_when_the_answer_breaks_halfway(
    app: FastAPI, client: AsyncClient
) -> None:
    async def half() -> AsyncIterator[str]:
        yield "початок"
        raise RuntimeError("обрив")

    @app.get("/half")
    async def broken_stream() -> StreamingResponse:
        return StreamingResponse(half())

    with capture_logs(processors=[merge_contextvars]) as logs, pytest.raises(RuntimeError):
        await client.get("/half")

    [entry] = [entry for entry in logs if entry["event"] == "request"]
    assert entry["path"] == "/half"


async def test_each_request_is_logged_once_with_its_result(client: AsyncClient) -> None:
    with capture_logs(processors=[merge_contextvars]) as logs:
        response = await client.get("/nothing-here")

    [entry] = [entry for entry in logs if entry["event"] == "request"]
    assert entry["path"] == "/nothing-here"
    assert entry["status"] == 404
    assert entry["request_id"] == response.headers["X-Request-ID"]
