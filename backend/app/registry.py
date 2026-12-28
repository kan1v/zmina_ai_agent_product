"""Єдине місце, де застосунок дізнається про свої модулі.

Новий модуль додаємо сюди. API бере звідси ендпоінти, воркер і черга — завдання,
міграції — моделі.
"""

from fastapi import APIRouter

from app.modules.accounts import router as accounts_router
from app.modules.accounts import tasks as accounts_tasks
from app.modules.accounts import team_router as accounts_team_router
from app.modules.catalog import router as catalog_router
from app.modules.catalog import tasks as catalog_tasks
from app.modules.knowledge import router as knowledge_router
from app.modules.knowledge import tasks as knowledge_tasks
from app.modules.system import dev_router as system_dev_router
from app.modules.system import router as system_router
from app.modules.system import tasks as system_tasks

ROUTERS: list[APIRouter] = [
    system_router.router,
    accounts_router.router,
    accounts_team_router.router,
    knowledge_router.router,
    catalog_router.router,
]

# Адреси, які приймають більше, ніж звичайний запит.
BODY_LIMITS: dict[str, int] = {**knowledge_router.BODY_LIMITS, **catalog_router.BODY_LIMITS}

# Лише для ENVIRONMENT=local.
LOCAL_ROUTERS: list[APIRouter] = [system_dev_router.router]

# Сам імпорт реєструє завдання в черзі. Список потрібен, щоб їх було видно в одному місці.
TASKS = [system_tasks, accounts_tasks, knowledge_tasks, catalog_tasks]
