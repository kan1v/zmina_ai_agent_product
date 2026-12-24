from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import error_response

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class OriginMiddleware:
    """Захист від CSRF: чужий сайт не може змінити дані від імені користувача.

    Браузер сам додає до таких запитів Origin, адресу сторінки, з якої їх надіслано.
    Сторінка не може її підробити. Запити без Origin надсилають не браузери, а програми:
    чужого cookie в них немає, тому їх пропускаємо.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in SAFE_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not is_same_site(origin, headers.get("host", "")):
                response = error_response(
                    403, "foreign_origin", "Запит надіслано зі стороннього сайту"
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def is_same_site(origin: str, host: str) -> bool:
    address = origin.partition("://")[2]
    return address != "" and address.lower() == host.lower()
