import time
from uuid import uuid4

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.contextvars import bound_contextvars

from app.core.errors import error_response

logger = structlog.get_logger()


class RequestContextMiddleware:
    """Дає кожному запиту номер, пише один рядок у лог і перехоплює неочікувані помилки.

    Номер є в заголовку відповіді, у тілі помилки та в кожному рядку логу цього запиту.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid4().hex
        started_at = time.perf_counter()
        status_code: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        with bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, send_with_request_id)
            except Exception:
                logger.error("request_failed", exc_info=True)
                if status_code is not None:
                    # Відповідь уже почали надсилати, іншу надіслати неможливо.
                    raise
                response = error_response(500, "internal_error", "Щось пішло не так")
                await response(scope, receive, send_with_request_id)
            finally:
                # Docker питає /health кожні кілька секунд, успішні перевірки не пишемо.
                if scope["path"] != "/health" or status_code != 200:
                    logger.info(
                        "request",
                        method=scope["method"],
                        path=scope["path"],
                        status=status_code,
                        duration_ms=round((time.perf_counter() - started_at) * 1000),
                    )
