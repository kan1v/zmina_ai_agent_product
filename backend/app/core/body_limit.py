from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Звичайний запит займає кілька кілобайтів. Для файлів на етапі 2 буде окремий ліміт.
MAX_BODY_BYTES = 1024 * 1024


class BodyLimitMiddleware:
    """Не дає одним великим запитом зайняти всю пам'ять.

    Рахує байти, що справді надійшли: заголовок Content-Length клієнт може й не надіслати.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        received = 0

        async def receive_with_limit() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_BODY_BYTES:
                raise HTTPException(413)
            return message

        await self.app(scope, receive_with_limit if scope["type"] == "http" else receive, send)
