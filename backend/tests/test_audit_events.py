"""Audit-Protokoll (#50): jede Aenderung an Artikel und Listing hinterlaesst ein Ereignis.

Ueber die echten Routen, Celery-Bausteine und `get_session`, denn dort wird der Akteur gesetzt.
"""

from datetime import UTC, date, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.routes import inventory, listings
from app.models import AuditEvent, Base
from app.models import base as model_base
from app.models.inventory import InventoryItem
from app.models.listing import Listing
from app.tasks import listing_check


@pytest.fixture
async def sessions(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(model_base, "async_session", maker)
    monkeypatch.setattr(listing_check, "async_session", maker)
    yield maker
    await engine.dispose()


@pytest.fixture
async def client(sessions):
    app = FastAPI()
    app.include_router(inventory.router, prefix="/inventory")
    app.include_router(listings.router, prefix="/inventory")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def _events(sessions) -> list[AuditEvent]:
    async with sessions() as session:
        return list((await session.execute(select(AuditEvent).order_by(AuditEvent.id))).scalars())


async def _add_radio(client) -> int:
    response = await client.post(
        "/inventory/",
        json={
            "item_type": "GENERIC",
            "set_name": "Radio",
            "buy_price": 20,
            "buy_date": "2026-01-10",
            "location_box": "B01",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def _add_listing(client, item_id: int) -> int:
    response = await client.post(
        f"/inventory/{item_id}/listings",
        json={"platform": "KLEINANZEIGEN", "current_price": 100, "min_price": 50, "listed_at": "2026-10-01"},
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def test_clicks_in_the_app_are_logged_as_human_with_before_and_after(sessions, client):
    item_id = await _add_radio(client)
    listing_id = await _add_listing(client, item_id)
    path = f"/inventory/{item_id}"
    assert (await client.patch(path, json={"location_box": "Kiste 3"})).status_code == 200
    changed = await client.patch(f"{path}/listings/{listing_id}", json={"current_price": 90})
    assert changed.status_code == 200, changed.text
    assert (await client.post(f"{path}/sell", json={"sell_price": 85, "sell_platform": "eBay"})).status_code == 200
    assert (await client.post(f"{path}/listings/{listing_id}/end")).status_code == 200

    events = await _events(sessions)

    assert {e.actor for e in events} == {"human"}
    assert {e.item_id for e in events} == {item_id}
    assert [(e.entity_type, e.action) for e in events] == [
        ("inventory_item", "created"),
        ("listing", "created"),
        ("inventory_item", "updated"),
        ("listing", "price_changed"),
        ("inventory_item", "status_changed"),
        ("listing", "status_changed"),
    ]
    created, _listed, moved, repriced, sold, ended = events
    assert created.before is None and created.after["buy_date"] == "2026-01-10"
    assert (moved.before, moved.after) == ({"location_box": "B01"}, {"location_box": "B03"})
    assert (repriced.before, repriced.after) == ({"current_price": 100}, {"current_price": 90})
    assert sold.before["status"] == "HOLDING"
    assert (sold.after["status"], sold.after["sell_price"]) == ("SOLD", 85)
    assert (ended.entity_id, ended.before, ended.after) == (listing_id, {"status": "ACTIVE"}, {"status": "ENDED"})


async def test_deleting_an_item_keeps_the_log_of_item_and_listing(sessions, client):
    item_id = await _add_radio(client)
    listing_id = await _add_listing(client, item_id)

    assert (await client.delete(f"/inventory/{item_id}")).status_code == 200

    deleted = {e.entity_type: e for e in await _events(sessions) if e.action == "deleted"}
    assert deleted["inventory_item"].before["set_name"] == "Radio"
    assert deleted["inventory_item"].after is None
    assert (deleted["listing"].entity_id, deleted["listing"].item_id) == (listing_id, item_id)


async def test_background_runs_are_logged_as_system(sessions, client, monkeypatch):
    item_id = await _add_radio(client)
    await _add_listing(client, item_id)

    async def _sent(_plan):
        return True

    monkeypatch.setattr(listing_check, "send_listing_check", _sent)
    result = await listing_check._check_async(datetime(2026, 12, 27, 8, 5, tzinfo=UTC))
    assert result["new_suggestions"] == 1

    event = (await _events(sessions))[-1]
    assert (event.actor, event.entity_type, event.action) == ("system", "listing", "price_changed")
    assert event.before["suggested_price"] is None
    assert event.after["suggested_price"] == 95


async def test_no_event_without_a_real_change_and_none_after_a_rollback(sessions):
    async with sessions() as session:
        item = InventoryItem(set_name="Radio", buy_date=date(2026, 1, 1), listings=[
            Listing(platform="EBAY", status="DRAFT", price_type="FIXED", current_price=10.0)
        ])  # fmt: skip
        session.add(item)
        await session.commit()
        before = len(await _events(sessions))

        item.set_name = "Radio"
        item.market_price_updated_at = datetime.now(UTC)  # nur ein Zeitstempel des Bewertungslaufs
        await session.commit()
        item.set_name = "Fernseher"
        await session.flush()
        await session.rollback()

    assert len(await _events(sessions)) == before
