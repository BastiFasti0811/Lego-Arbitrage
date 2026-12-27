"""Aufgabenliste nachziehen (Celery Beat, alle 30 Minuten). Regeln: `app.services.work_tasks`."""

from datetime import UTC, datetime

import structlog

from app.models.base import async_session
from app.services.work_tasks import load_items, sync_tasks
from app.tasks.async_runner import run_async as _run_async
from app.tasks.celery_app import celery_app

logger = structlog.get_logger()


@celery_app.task(name="app.tasks.work_tasks.sync_work_tasks_task")
def sync_work_tasks_task() -> dict:
    return _run_async(_sync_async())


async def _sync_async() -> dict:
    async with async_session() as session:
        result = await sync_tasks(session, await load_items(session), datetime.now(UTC))
        await session.commit()
    counts = {"opened": result.opened, "closed": result.closed, "open": len(result.open_tasks)}
    logger.info("work_tasks.synced", **counts)
    return counts
