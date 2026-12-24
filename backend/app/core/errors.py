from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from structlog.contextvars import get_contextvars


class AppError(Exception):
    """Очікувана помилка. Її код і текст бачить користувач.

    Сервіси викидають нащадків цього класу й нічого не знають про HTTP.
    """

    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class UnauthorizedError(AppError):
    """Невідомо, хто це: треба увійти."""

    status_code = status.HTTP_401_UNAUTHORIZED


class ForbiddenError(AppError):
    """Відомо, хто це, але цього йому не можна."""

    status_code = status.HTTP_403_FORBIDDEN


class NotFoundError(AppError):
    """Об'єкта немає або він належить іншому бізнесу. Різницю назовні не показуємо."""

    status_code = status.HTTP_404_NOT_FOUND


class ConflictError(AppError):
    status_code = status.HTTP_409_CONFLICT


class TooLargeError(AppError):
    status_code = status.HTTP_413_CONTENT_TOO_LARGE


class TooManyRequestsError(AppError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS


class OverloadedError(AppError):
    """Сервер зараз не встигає. Краще швидка відмова, ніж довге очікування."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


# Помилки самого FastAPI: невідома адреса, не той метод, завелике тіло.
HTTP_ERRORS = {
    404: ("not_found", "Не знайдено"),
    405: ("method_not_allowed", "Цей метод тут не підтримується"),
    413: ("body_too_large", "Запит завеликий"),
}


def error_response(status_code: int, code: str, message: str, **extra: Any) -> JSONResponse:
    """Єдиний вигляд усіх помилок API."""
    request_id = get_contextvars().get("request_id")
    error = {"code": code, "message": message, "request_id": request_id, **extra}
    return JSONResponse({"error": error}, status_code=status_code)


async def handle_app_error(request: Request, error: AppError) -> JSONResponse:
    return error_response(error.status_code, error.code, error.message)


async def handle_http_error(request: Request, error: HTTPException) -> JSONResponse:
    code, message = HTTP_ERRORS.get(error.status_code, ("http_error", "Запит не виконано"))
    response = error_response(error.status_code, code, message)
    response.headers.update(error.headers or {})
    return response


def field_name(item: dict[str, Any]) -> str:
    source, *path = item["loc"]  # звідки поле (body, query, path) і шлях до нього
    if not path or item["type"] == "json_invalid":
        return str(source)  # немає всього тіла, або це не JSON і замість поля номер символу
    return ".".join(map(str, path))


async def handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    # Самі значення не повертаємо: серед них може бути пароль.
    fields = [{"field": field_name(item), "code": item["type"]} for item in error.errors()]
    return error_response(422, "validation_error", "Перевірте заповнені поля", fields=fields)


def add_error_handlers(app: FastAPI) -> None:
    app.exception_handler(AppError)(handle_app_error)
    app.exception_handler(HTTPException)(handle_http_error)
    app.exception_handler(RequestValidationError)(handle_validation_error)
