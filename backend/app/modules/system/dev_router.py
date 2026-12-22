from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.queue import Queue, enqueue

# Підключається лише за ENVIRONMENT=local.
router = APIRouter(prefix="/dev", tags=["Для розробки"])


class PingRequest(BaseModel):
    queue: Queue = Queue.REPLIES


class PingResponse(BaseModel):
    job_id: int


@router.post("/ping", status_code=status.HTTP_202_ACCEPTED)
async def send_ping(
    body: PingRequest, session: Annotated[AsyncSession, Depends(get_session)]
) -> PingResponse:
    """Ставить пробне завдання в чергу. Результат видно в логах воркера."""
    job_id = await enqueue(session, "system.ping", queue=body.queue)
    await session.commit()
    return PingResponse(job_id=job_id)
