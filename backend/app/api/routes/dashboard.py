"""Startseite: offene Aufgaben, neue Posten, laufende Anzeigen, 90-Tage-Liste (#50).

Die Fehlerliste der Startseite kommt aus /api/system/status, derselben Quelle wie die
Statusanzeige im Kopf.
"""

from datetime import UTC, date, datetime, timedelta

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.stock_location import location_label
from app.models import get_session
from app.models.inventory import InventoryStatus
from app.models.work_task import ReviewResolution, TaskKind, WorkTask
from app.services.listing_check import days_online, item_label
from app.services.listing_rules import as_utc
from app.services.work_tasks import (
    REVIEW_AFTER_DAYS,
    RUNNING,
    SyncResult,
    TaskAnswerError,
    answer_task,
    first_listed_on,
    review_due_on,
    sync_tasks,
)

logger = structlog.get_logger()
router = APIRouter()

NEW_ITEM_DAYS = 14


class TaskResponse(BaseModel):
    id: int
    kind: str
    item_id: int | None
    entity_id: int
    payload: dict
    priority: int
    due_at: datetime
    is_due: bool


class NewItemResponse(BaseModel):
    item_id: int
    label: str
    created_at: datetime
    location: str | None  # Kiste/Fach, sonst der alte Freitext


class ActiveListingResponse(BaseModel):
    listing_id: int
    item_id: int
    label: str
    platform: str
    status: str
    price: float | None
    url: str | None
    days_online: int | None
    sold: bool  # Artikel ist verkauft, die Anzeige muss weg


class ReviewItemResponse(BaseModel):
    item_id: int
    label: str
    listed_since: date
    days: int
    task_id: int | None  # offene Pruefung; None: beantwortet, wartet auf next_review_on
    last_resolution: str | None
    next_review_on: date


class DashboardResponse(BaseModel):
    tasks: list[TaskResponse]  # ohne 90-Tage-Pruefungen, die stehen in review_items
    new_items: list[NewItemResponse]
    new_item_days: int
    active_listings: list[ActiveListingResponse]
    review_items: list[ReviewItemResponse]
    review_after_days: int


class TaskDoneRequest(BaseModel):
    resolution: ReviewResolution | None = None


def _review_items(synced: SyncResult, now: datetime) -> list[ReviewItemResponse]:
    open_reviews = {t.entity_id: t.id for t in synced.open_tasks if t.kind == TaskKind.PRUEFUNG_90D.value}
    entries = []
    for item in synced.items:
        answer = synced.answers.get(item.id)
        next_review_on = review_due_on(item, answer.closed_at if answer else None)
        if next_review_on is None:
            continue
        listed_since = first_listed_on(item)
        days = (now.date() - listed_since).days
        if days < REVIEW_AFTER_DAYS:
            continue
        entries.append(
            ReviewItemResponse(
                item_id=item.id,
                label=item_label(item),
                listed_since=listed_since,
                days=days,
                task_id=open_reviews.get(item.id),
                last_resolution=answer.resolution if answer else None,
                next_review_on=next_review_on,
            )
        )
    return sorted(entries, key=lambda e: (e.task_id is None, -e.days, e.item_id))


def _task_response(task: WorkTask, now: datetime) -> TaskResponse:
    due_at = as_utc(task.due_at)
    return TaskResponse(
        id=task.id,
        kind=task.kind,
        item_id=task.item_id,
        entity_id=task.entity_id,
        payload=task.payload,
        priority=task.priority,
        due_at=due_at,
        is_due=due_at <= now,
    )


def build_dashboard(synced: SyncResult, now: datetime) -> DashboardResponse:
    items = synced.items
    new_since = now - timedelta(days=NEW_ITEM_DAYS)
    new_items = [
        NewItemResponse(
            item_id=item.id,
            label=item_label(item),
            created_at=as_utc(item.created_at),
            location=location_label(item) or item.storage_location,
        )
        for item in items
        if item.status == InventoryStatus.HOLDING.value and as_utc(item.created_at) >= new_since
    ]
    active = [
        ActiveListingResponse(
            listing_id=listing.id,
            item_id=item.id,
            label=item_label(item),
            platform=listing.platform,
            status=listing.status,
            price=listing.current_price,
            url=listing.url,
            days_online=days_online(listing, now),
            sold=item.status == InventoryStatus.SOLD.value,
        )
        for item in items
        for listing in item.listings
        if listing.status in RUNNING
    ]
    return DashboardResponse(
        tasks=[_task_response(t, now) for t in synced.open_tasks if t.kind != TaskKind.PRUEFUNG_90D.value],
        new_items=sorted(new_items, key=lambda e: (e.created_at, e.item_id), reverse=True),
        new_item_days=NEW_ITEM_DAYS,
        active_listings=sorted(active, key=lambda e: (-(e.days_online or 0), e.listing_id)),
        review_items=_review_items(synced, now),
        review_after_days=REVIEW_AFTER_DAYS,
    )


@router.get("/dashboard", response_model=DashboardResponse)
async def dashboard(session: AsyncSession = Depends(get_session)) -> DashboardResponse:
    """Zieht die Aufgabenliste nach, damit ein eben erledigter Handgriff sofort verschwindet."""
    now = datetime.now(UTC)
    synced = await sync_tasks(session, now)
    response = build_dashboard(synced, now)
    await session.commit()
    return response


@router.post("/tasks/{task_id}/done")
async def finish_task(task_id: int, data: TaskDoneRequest, session: AsyncSession = Depends(get_session)) -> dict:
    """90-Tage-Pruefung beantworten oder Kaeufernachricht als gesehen abhaken."""
    try:
        await answer_task(session, task_id, data.resolution, datetime.now(UTC))
    except TaskAnswerError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await session.commit()
    logger.info("work_task.answered", task_id=task_id, resolution=data.resolution)
    return {"status": "done", "id": task_id}
