"""Aufgabenliste, 90-Tage-Pruefung und Startseite (#50).

Mit DATABASE_URL auf Postgres laufen dieselben Tests dort (CI), sonst auf SQLite.
"""

import asyncio
import os
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.routes import dashboard
from app.models import Base, WorkTask
from app.models import base as model_base
from app.models.inventory import InventoryItem
from app.models.inventory_photo import InventoryPhoto
from app.models.listing import Listing
from app.services.work_tasks import lock_tasks, review_due_on, sync_tasks
from app.tasks import work_tasks as celery_work_tasks

DATABASE_URL = os.environ.get("DATABASE_URL", "")
POSTGRES = DATABASE_URL.startswith("postgresql+asyncpg")
NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)


@pytest.fixture
async def sessions(monkeypatch):
    schema = f"test_{uuid4().hex}"
    if POSTGRES:
        fast = {"synchronous_commit": "off"}  # Wegwerf-Schema: nicht auf die Platte warten
        admin = create_async_engine(DATABASE_URL, connect_args={"server_settings": fast})
        async with admin.begin() as connection:
            await connection.execute(text(f"CREATE SCHEMA {schema}"))
        engine = create_async_engine(
            DATABASE_URL, connect_args={"server_settings": {**fast, "search_path": schema}}
        )
    else:
        engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        monkeypatch.setattr(model_base, "async_session", maker)
        monkeypatch.setattr(celery_work_tasks, "async_session", maker)
        yield maker
    finally:
        await engine.dispose()
        if POSTGRES:
            async with admin.begin() as connection:
                await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await admin.dispose()


@pytest.fixture
async def client(sessions):
    app = FastAPI()
    app.include_router(dashboard.router, prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


def _listing(platform="KLEINANZEIGEN", status="ACTIVE", listed_days_ago=10, **values) -> Listing:
    listed_at = None if listed_days_ago is None else (datetime.now(UTC) - timedelta(days=listed_days_ago)).date()
    return Listing(
        **{"platform": platform, "status": status, "price_type": "VB", "current_price": 100.0, "listed_at": listed_at}
        | values
    )


async def _add(sessions, *listings, status="HOLDING", photo=False, **values) -> int:
    async with sessions() as session:
        item = InventoryItem(set_name="Radio", buy_date=date(2020, 1, 1), status=status, listings=list(listings))
        for key, value in values.items():
            setattr(item, key, value)
        if photo:
            item.photos = [InventoryPhoto(filename="a.jpg", sort_order=0)]
        session.add(item)
        await session.commit()
        return item.id


async def _change(sessions, model, row_id, **values) -> None:
    async with sessions() as session:
        row = await session.get(model, row_id)
        for key, value in values.items():
            setattr(row, key, value)
        await session.commit()


async def _tasks(sessions, now=None) -> list[WorkTask]:
    """Ein Abgleich, danach alle Zeilen in Anlagereihenfolge."""
    async with sessions() as session:
        await sync_tasks(session, now or datetime.now(UTC))
        await session.commit()
        return list((await session.execute(select(WorkTask).order_by(WorkTask.id))).scalars())


# ── Aufgaben aus dem Bestand ────────────────────────────────────────


async def test_sold_on_ebay_asks_to_remove_the_kleinanzeigen_ad_until_it_is_ended(sessions):
    await _add(sessions, _listing(url="https://www.kleinanzeigen.de/1"), status="SOLD", sell_platform="eBay")

    (task,) = await _tasks(sessions)
    assert (task.kind, task.status, task.priority) == ("kleinanzeigen_entfernen", "OPEN", 1)
    assert (task.payload["sold_via"], task.payload["url"]) == ("eBay", "https://www.kleinanzeigen.de/1")

    await _change(sessions, Listing, task.entity_id, status="ENDED")
    (task,) = await _tasks(sessions)
    assert (task.status, task.closed_by, task.resolution) == ("DONE", "system", None)


async def test_sold_elsewhere_asks_to_end_the_ebay_offer(sessions):
    await _add(sessions, _listing("EBAY"), status="SOLD", sell_platform="Kleinanzeigen")
    assert [t.kind for t in await _tasks(sessions)] == ["ebay_beenden"]


async def test_kleinanzeigen_draft_becomes_a_task_that_names_what_is_missing(sessions):
    draft = {"status": "DRAFT", "listed_days_ago": None}
    text_there = {"title": "Radio", "body": "Radio, gebraucht und funktionsfähig. Abholung oder Versand."}
    await _add(sessions, _listing(**draft, **text_there), photo=True, location_box="B01")
    await _add(sessions, _listing(**draft, **text_there, current_price=None))
    await _add(sessions, _listing("EBAY", **draft), photo=True)  # stellt die App selbst ein

    ready, incomplete = await _tasks(sessions)
    assert (ready.kind, ready.payload["missing"], ready.priority) == ("kleinanzeigen_einstellen", [], 3)
    assert (incomplete.payload["missing"], incomplete.priority) == (
        ["Lagerort fehlt", "Keine Fotos am Posten hinterlegt", "Preis fehlt"],
        4,
    )


async def test_no_posting_task_next_to_a_running_ad(sessions):
    """Dieselbe Regel wie im Verkaufs-Cockpit."""
    draft = _listing(status="DRAFT", listed_days_ago=None)
    await _add(sessions, draft, _listing("EBAY"), photo=True, location_box="B01")
    assert await _tasks(sessions) == []


async def test_ready_drafts_with_the_highest_price_come_first(sessions, client):
    draft = {"status": "DRAFT", "listed_days_ago": None}
    for price in (50.0, 200.0, 100.0):
        await _add(sessions, _listing(**draft, current_price=price))
    tasks = (await client.get("/api/dashboard")).json()["tasks"]
    assert [t["payload"]["price"] for t in tasks] == [200.0, 100.0, 50.0]


async def test_posting_order_ignores_which_sync_created_the_task(sessions, client):
    draft = {"status": "DRAFT", "listed_days_ago": None}
    ready = {"title": "Radio", "body": "Radio, gebraucht und funktionsfähig. Abholung oder Versand."}
    for price in (20.0, 200.0, 100.0):
        await _add(sessions, _listing(**draft, **ready, current_price=price), photo=True, location_box="B01")
        await client.get("/api/dashboard")  # je Entwurf ein eigener Abgleich, also ein eigenes due_at
    await _add(sessions, _listing(**draft, current_price=900.0))  # unvollstaendig: trotz Preis zuletzt

    tasks = (await client.get("/api/dashboard")).json()["tasks"]
    assert [t["payload"]["price"] for t in tasks] == [200.0, 100.0, 20.0, 900.0]


async def test_price_suggestion_is_one_task_that_follows_the_snooze(sessions):
    suggested = datetime.now(UTC) - timedelta(hours=1)
    await _add(sessions, _listing(suggested_price=95.0, suggestion_reason="21 Tage", suggestion_at=suggested))
    (task,) = await _tasks(sessions)
    assert (task.kind, task.payload["suggested_price"]) == ("preis_bestaetigen", 95.0)

    later = datetime.now(UTC) + timedelta(days=3)
    await _change(sessions, Listing, task.entity_id, snoozed_until=later)
    (same,) = await _tasks(sessions)
    assert same.id == task.id
    assert same.due_at.replace(tzinfo=UTC) == later

    await _change(sessions, Listing, task.entity_id, suggested_price=None)
    assert [t.status for t in await _tasks(sessions)] == ["DONE"]


# ── 90-Tage-Pruefung ────────────────────────────────────────────────


@pytest.mark.parametrize(("days", "expected"), [(89, []), (90, ["pruefung_90d"])])
async def test_review_starts_90_days_after_the_first_ad(sessions, days, expected):
    # Neu eingestellt: Die alte Anzeige zaehlt.
    await _add(sessions, _listing(status="ENDED", listed_days_ago=days), _listing(listed_days_ago=5))
    assert [t.kind for t in await _tasks(sessions)] == expected


async def test_items_never_offered_are_not_reviewed(sessions):
    await _add(sessions)  # seit 2020 im Bestand, nie inseriert
    assert await _tasks(sessions) == []


async def test_answering_the_review_changes_nothing_else_and_restarts_the_clock(sessions, client):
    item_id = await _add(sessions, _listing(listed_days_ago=120))
    (entry,) = (await client.get("/api/dashboard")).json()["review_items"]
    assert (entry["item_id"], entry["days"], entry["last_resolution"]) == (item_id, 120, None)

    url = f"/api/tasks/{entry['task_id']}/done"
    assert (await client.post(url, json={})).status_code == 400
    assert (await client.post(url, json={"resolution": "verkaufen"})).status_code == 422
    assert (await client.post(url, json={"resolution": "buendeln"})).status_code == 200
    assert (await client.post(url, json={"resolution": "buendeln"})).status_code == 409

    (entry,) = (await client.get("/api/dashboard")).json()["review_items"]
    assert (entry["task_id"], entry["last_resolution"]) == (None, "buendeln")
    assert entry["next_review_on"] == (datetime.now(UTC).date() + timedelta(days=90)).isoformat()
    async with sessions() as session:
        item = await session.get(InventoryItem, item_id)
        assert (item.status, [x.status for x in item.listings]) == ("HOLDING", ["ACTIVE"])

    again = await _tasks(sessions, datetime.now(UTC) + timedelta(days=91))
    assert [(t.kind, t.status) for t in again] == [("pruefung_90d", "DONE"), ("pruefung_90d", "OPEN")]


async def test_a_sale_closes_the_review_without_counting_as_an_answer(sessions):
    item_id = await _add(sessions, _listing(listed_days_ago=120))
    await _tasks(sessions)
    await _change(sessions, InventoryItem, item_id, status="SOLD")

    review = (await _tasks(sessions))[0]
    assert (review.status, review.closed_by, review.resolution) == ("DONE", "system", None)


def test_review_date_without_timezone_from_sqlite():
    item = InventoryItem(status="HOLDING", listings=[Listing(listed_at=date(2026, 1, 1))])
    assert review_due_on(item, datetime(2026, 5, 1, 10)) == date(2026, 7, 30)


# ── Startseite ──────────────────────────────────────────────────────


async def test_dashboard_shows_tasks_new_items_and_active_listings(sessions, client):
    sold = await _add(sessions, _listing(listed_days_ago=3), status="SOLD", sell_platform="eBay")
    draft = await _add(sessions, _listing(status="DRAFT", listed_days_ago=None), location_box="B01", location_slot="2")
    old = await _add(sessions, _listing("EBAY", "PAUSED", listed_days_ago=20))
    await _change(sessions, InventoryItem, old, created_at=datetime.now(UTC) - timedelta(days=15))

    body = (await client.get("/api/dashboard")).json()

    assert [(t["kind"], t["item_id"], t["is_due"]) for t in body["tasks"]] == [
        ("kleinanzeigen_entfernen", sold, True),
        ("kleinanzeigen_einstellen", draft, True),
    ]
    assert [(i["item_id"], i["location"]) for i in body["new_items"]] == [(draft, "B01/2")]
    assert [(x["item_id"], x["status"], x["sold"]) for x in body["active_listings"]] == [
        (old, "PAUSED", False),
        (sold, "ACTIVE", True),
    ]
    assert body["review_items"] == []


async def test_empty_dashboard(client):
    body = (await client.get("/api/dashboard")).json()
    assert (body["tasks"], body["new_items"], body["active_listings"], body["review_items"]) == ([], [], [], [])


async def test_buyer_message_stays_until_someone_has_seen_it(sessions, client):
    async with sessions() as session:
        session.add(WorkTask(
            kind="nachricht_ansehen", entity_type="listing", entity_id=1, priority=2, status="OPEN", due_at=NOW,
            payload={"type": "preisvorschlag", "label": "Radio", "text": "80 € VB?"},
        ))  # fmt: skip
        await session.commit()

    (task,) = (await client.get("/api/dashboard")).json()["tasks"]
    assert (await client.post(f"/api/tasks/{task['id']}/done", json={"resolution": "buendeln"})).status_code == 400
    assert (await client.post(f"/api/tasks/{task['id']}/done", json={})).status_code == 200
    assert (await client.get("/api/dashboard")).json()["tasks"] == []


async def test_derived_tasks_cannot_be_ticked_off_by_hand(sessions, client):
    await _add(sessions, _listing(), status="SOLD")
    (task,) = (await client.get("/api/dashboard")).json()["tasks"]
    assert (await client.post(f"/api/tasks/{task['id']}/done", json={})).status_code == 409
    assert (await client.post("/api/tasks/9999/done", json={})).status_code == 404


async def test_celery_run_opens_tasks_without_anyone_looking(sessions):
    await _add(sessions, _listing(listed_days_ago=100))
    assert await celery_work_tasks._sync_async() == {"opened": 1, "closed": 0, "open": 1}
    assert await celery_work_tasks._sync_async() == {"opened": 0, "closed": 0, "open": 1}


@pytest.mark.skipif(not POSTGRES, reason="braucht Postgres")
async def test_two_dashboards_at_once_create_each_task_once(sessions, client):
    for _ in range(5):
        await _add(sessions, _listing(listed_days_ago=100))

    responses = await asyncio.gather(*(client.get("/api/dashboard") for _ in range(6)))

    assert [r.status_code for r in responses] == [200] * 6
    async with sessions() as session:
        assert len((await session.execute(select(WorkTask.id))).all()) == 5


@pytest.mark.skipif(not POSTGRES, reason="braucht Postgres")
async def test_a_waiting_sync_sees_what_was_sold_in_the_meantime(sessions, client):
    item_id = await _add(sessions, _listing("EBAY"))
    async with sessions() as other:
        await lock_tasks(other)
        waiting = asyncio.create_task(client.get("/api/dashboard"))
        await asyncio.sleep(0.3)  # steht jetzt vor der Sperre
        await _change(sessions, InventoryItem, item_id, status="SOLD")
        await other.commit()

    assert [t["kind"] for t in (await waiting).json()["tasks"]] == ["ebay_beenden"]
