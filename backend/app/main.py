from fastapi import FastAPI

from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings, get_settings
from app.core.errors import add_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core.origin import OriginMiddleware
from app.registry import BODY_LIMITS, LOCAL_ROUTERS, ROUTERS


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(json=not settings.is_local)

    # Опис API показує всі адреси, тому на сервері його закрито.
    app = FastAPI(
        title="Зміна API",
        docs_url="/docs" if settings.is_local else None,
        redoc_url="/redoc" if settings.is_local else None,
        openapi_url="/openapi.json" if settings.is_local else None,
    )
    # Останній доданий виконується першим, тому кожна відмова має номер і рядок у лозі.
    app.add_middleware(BodyLimitMiddleware, limits=BODY_LIMITS)
    app.add_middleware(OriginMiddleware)
    app.add_middleware(RequestContextMiddleware)
    add_error_handlers(app)

    for router in ROUTERS + (LOCAL_ROUTERS if settings.is_local else []):
        app.include_router(router)
    return app


app = create_app()
