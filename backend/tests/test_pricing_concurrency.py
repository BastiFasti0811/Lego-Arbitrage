"""Klicks waehrend der Preisautomatik und parallele Klicks (#48, Review PR #77).

Braucht Postgres, weil SQLite kein FOR UPDATE kennt. Die CI setzt DATABASE_URL; ohne
sie entfallen die Tests. Jeder Test arbeitet in einem eigenen Schema, die uebrigen
Tabellen der Datenbank bleiben unberuehrt.
"""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.routes import inventory as inventory_routes
from app.api.routes import listings as listing_routes
from app.models import Base, get_session
from app.models.inventory import InventoryItem
from app.models.listing import Listing, ListingPriceChange
from app.models.settings import AppSetting
from app.notifications.telegram_bot import format_listing_check
from app.services import auto_pricing
from app.services.ebay_api import EbayClient
from app.tasks import listing_check
from tests.test_ebay_listing import CONFIG, _fresh_token_cache

__all__ = ["_fresh_token_cache"]  # Fixture

DATABASE_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not DATABASE_URL.startswith("postgresql+asyncpg"), reason="braucht Postgres")
WAIT = 10  # Sekunden, bis ein haengender Ablauf als Fehler zaehlt


@pytest.fixture
async def sessions():
    schema = f"test_{uuid4().hex}"
    fast = {"synchronous_commit": "off"}  # Wegwerf-Schema: nicht auf die Platte warten
    admin = create_async_engine(DATABASE_URL, connect_args={"server_settings": fast})
    async with admin.begin() as connection:
        await connection.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_async_engine(
        DATABASE_URL, pool_size=10, connect_args={"server_settings": {**fast, "search_path": schema}}
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await admin.dispose()


class Ebay:
    """Merkt sich gesetzte Preise und haelt den ersten Aufruf auf Wunsch an."""

    def __init__(self):
        self.pushes: list[tuple[str, float]] = []
        self.started = asyncio.Event()
        self.go_on = asyncio.Event()
        self.go_on.set()
        self.timeout = False

    async def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "x", "expires_in": 7200})
        assert request.url.path.endswith("bulk_update_price_quantity"), request.url
        offer = json.loads(request.content)["requests"][0]["offers"][0]
        self.started.set()
        await self.go_on.wait()
        if self.timeout:
            raise httpx.ReadTimeout("timeout", request=request)
        self.pushes.append((offer["offerId"], float(offer["price"]["value"])))
        return httpx.Response(200, json={"responses": [{"statusCode": 200, "offerId": offer["offerId"]}]})


@pytest.fixture
def ebay(monkeypatch):
    server = Ebay()
    client = partial(EbayClient, CONFIG, transport=httpx.MockTransport(server.handler))
    monkeypatch.setattr(auto_pricing, "ebay_client", lambda: client(confirmed=True))
    monkeypatch.setattr(auto_pricing, "is_configured", lambda: True)
    monkeypatch.setattr(listing_routes, "ebay_client", lambda confirmed: client(confirmed=confirmed))
    return server


@pytest.fixture
def plans(monkeypatch, sessions):
    sent = []

    async def _send(plan):
        sent.append(plan)
        return True

    monkeypatch.setattr(listing_check, "async_session", sessions)
    monkeypatch.setattr(listing_check, "send_listing_check", _send)
    return sent


@pytest.fixture
async def http(sessions):
    app = FastAPI()
    app.include_router(inventory_routes.router, prefix="/inventory")
    app.include_router(listing_routes.router, prefix="/inventory")

    async def _session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/inventory/") as client:
        yield client


async def _seed(sessions, *, platform="EBAY", suggested=None):
    """Zwei faellige Angebote zu 200 EUR (Posten 1 und 2, Listing 1 und 2), Automatik frei."""
    now = datetime.now(UTC)
    async with sessions() as session:
        for n in (1, 2):
            session.add(
                InventoryItem(
                    id=n, set_number=f"7519{n}", set_name=f"Set {n}", buy_price=50.0, buy_shipping=0.0,
                    buy_date=(now - timedelta(days=300)).date(), condition="NEW_SEALED", quantity=1, status="HOLDING",
                )
            )
        await session.flush()
        for n in (1, 2):
            api = {"ebay_sku": f"LA-S-{n}-{n}", "ebay_offer_id": f"O{n}"} if platform == "EBAY" else {}
            session.add(
                Listing(
                    id=n, item_id=n, platform=platform, status="ACTIVE", price_type="FIXED",
                    listed_at=(now - timedelta(days=30)).date(), current_price=200.0, check_interval_days=21,
                    price_drop_percent=5.0, next_check_at=now - timedelta(hours=1),
                    suggested_price=suggested, suggestion_reason="30 Tage online" if suggested else None, **api,
                )
            )
        await session.flush()
        for _ in range(20):  # 20 Bestaetigungen; Erhoehungen zaehlen nicht gegen die Hoechstzahl
            session.add(
                ListingPriceChange(
                    listing_id=1, changed_at=now - timedelta(days=100), old_price=1.0, new_price=2.0,
                    source="SUGGESTION",
                )
            )
        session.add(AppSetting(key="auto_pricing", value="true", category="pricing"))
        await session.commit()


async def _listing(sessions, listing_id):
    async with sessions() as session:
        return await session.get(Listing, listing_id)


async def _changes(sessions, listing_id):
    async with sessions() as session:
        rows = await session.execute(
            select(ListingPriceChange)
            .where(ListingPriceChange.listing_id == listing_id, ListingPriceChange.old_price != 1.0)
            .order_by(ListingPriceChange.id)
        )
        return [(row.old_price, row.new_price, row.source) for row in rows.scalars()]


async def _run_with_click(ebay, click):
    """Lauf starten, den ersten eBay-Aufruf (Angebot 1) anhalten, klicken, weiterlaufen lassen."""
    ebay.go_on.clear()
    run = asyncio.create_task(listing_check._check_async())
    await asyncio.wait_for(ebay.started.wait(), WAIT)
    ebay.started.clear()
    clicked = asyncio.create_task(click())
    # Ein Klick auf Angebot 1 wartet auf die Sperre, einer auf Angebot 2 laeuft durch.
    await asyncio.wait({clicked}, timeout=0.5)
    ebay.go_on.set()
    await asyncio.wait_for(run, WAIT)
    return await asyncio.wait_for(clicked, WAIT)


async def test_without_a_click_both_offers_drop(sessions, ebay, plans):
    await _seed(sessions)
    await listing_check._check_async()
    assert sorted(ebay.pushes) == [("O1", 190.0), ("O2", 190.0)]
    assert await _changes(sessions, 2) == [(200.0, 190.0, "AUTO")]


@pytest.mark.parametrize(
    ("method", "path", "body", "price", "changes"),
    [
        pytest.param("PATCH", "2/listings/2?confirm_ebay=true", {"current_price": 250}, 250.0,
                     [(200.0, 250.0, "MANUAL")], id="Preis von Hand"),
        pytest.param("POST", "2/listings/2/suggestion/dismiss", None, 200.0, [], id="Verwerfen"),
        pytest.param("POST", "2/listings/2/suggestion/snooze", None, 200.0, [], id="Spaeter"),
        pytest.param("PATCH", "2/listings/2", {"min_price": 199}, 200.0, [], id="Schmerzgrenze"),
        pytest.param("PATCH", "2/listings/2", {"view_count": 5}, 200.0, [], id="Aufrufe"),
        pytest.param("POST", "2/listings/2/suggestion/accept?confirm_ebay=true", None, 190.0,
                     [(200.0, 190.0, "SUGGESTION")], id="Uebernehmen"),
        pytest.param("POST", "2/sell", {"sell_price": 180, "sell_platform": "Kleinanzeigen"}, 200.0, [],
                     id="Verkauf"),
        pytest.param("PATCH", "2/listings/2", {"check_interval_days": 60}, 200.0, [], id="Intervall"),
    ],
)
async def test_a_click_during_the_run_wins(sessions, ebay, plans, http, method, path, body, price, changes):
    await _seed(sessions)
    response = await _run_with_click(ebay, lambda: http.request(method, path, json=body))

    assert response.status_code == 200, response.text
    listing = await _listing(sessions, 2)
    assert listing.current_price == price
    assert await _changes(sessions, 2) == changes
    # eBay hat denselben Preis wie die App, und nur der Klick hat ihn gesetzt.
    assert [p for offer, p in ebay.pushes if offer == "O2"] == [new for _old, new, _source in changes]
    assert ("O1", 190.0) in ebay.pushes
    [plan] = plans
    assert [e.listing_id for e in plan.applied] == [1] and plan.suggestions == []


async def test_an_outdated_proposal_is_withdrawn(sessions, ebay, plans, http):
    await _seed(sessions)
    await _run_with_click(ebay, lambda: http.patch("2/listings/2", json={"view_count": 5}))
    assert (await _listing(sessions, 2)).suggested_price is None


async def test_a_snoozed_proposal_stays_open(sessions, ebay, plans, http):
    await _seed(sessions)
    await _run_with_click(ebay, lambda: http.post("2/listings/2/suggestion/snooze"))
    listing = await _listing(sessions, 2)
    assert listing.suggested_price == 190.0 and listing.snoozed_until is not None


async def test_switching_the_automatic_off_stops_the_run(sessions, ebay, plans):
    await _seed(sessions)

    async def _switch_off():
        async with sessions() as session:
            row = (await session.execute(select(AppSetting).where(AppSetting.key == "auto_pricing"))).scalar_one()
            row.value = "false"
            await session.commit()

    await _run_with_click(ebay, _switch_off)
    assert ebay.pushes == [("O1", 190.0)]
    assert (await _listing(sessions, 2)).suggested_price == 190.0


async def test_a_manual_price_waits_for_the_running_push(sessions, ebay, plans, http):
    """Klick auf das Angebot, das gerade zu eBay geht: Der spaetere Preis gilt auch dort."""
    await _seed(sessions)
    response = await _run_with_click(
        ebay, lambda: http.patch("1/listings/1?confirm_ebay=true", json={"current_price": 250})
    )
    assert response.status_code == 200
    assert [p for offer, p in ebay.pushes if offer == "O1"] == [190.0, 250.0]
    assert await _changes(sessions, 1) == [(200.0, 190.0, "AUTO"), (190.0, 250.0, "MANUAL")]


async def test_overlapping_runs_drop_once(sessions, ebay, plans, monkeypatch):
    """F4: Beide Laeufe haben geladen, bevor einer schreibt."""
    await _seed(sessions)
    barrier = asyncio.Barrier(2)
    original = listing_check.shipping_costs_for_active

    async def _together(session, items):
        await barrier.wait()
        return await original(session, items)

    monkeypatch.setattr(listing_check, "shipping_costs_for_active", _together)
    await asyncio.wait_for(asyncio.gather(listing_check._check_async(), listing_check._check_async()), WAIT)

    assert sorted(ebay.pushes) == [("O1", 190.0), ("O2", 190.0)]
    for listing_id in (1, 2):
        assert await _changes(sessions, listing_id) == [(200.0, 190.0, "AUTO")]
        assert (await _listing(sessions, listing_id)).suggested_price is None


async def test_a_failed_push_is_named_in_the_message(sessions, ebay, plans):
    """F5: Sonst sieht der Vorschlag aus wie jeder andere."""
    await _seed(sessions)
    ebay.timeout = True
    await listing_check._check_async()
    [plan] = plans
    assert plan.applied == [] and all(entry.auto_error for entry in plan.suggestions)
    assert "Automatik gescheitert" in format_listing_check(plan)
    assert (await _listing(sessions, 1)).suggested_price == 190.0


@pytest.mark.parametrize("platform", ["KLEINANZEIGEN", "EBAY"])
async def test_parallel_accepts_count_once(sessions, ebay, http, platform):
    await _seed(sessions, platform=platform, suggested=190.0)
    accept = "2/listings/2/suggestion/accept?confirm_ebay=true"
    responses = await asyncio.wait_for(asyncio.gather(*(http.post(accept) for _ in range(5))), WAIT)

    assert sorted(r.status_code for r in responses) == [200, 400, 400, 400, 400]
    assert await _changes(sessions, 2) == [(200.0, 190.0, "SUGGESTION")]
    assert ebay.pushes == ([("O2", 190.0)] if platform == "EBAY" else [])
    async with sessions() as session:
        assert (await auto_pricing.load_auto_pricing(session)).confirmed == 21


@pytest.mark.parametrize(
    ("path", "body", "word"),
    [
        ("2", {"buy_price": None}, "Einkaufspreis"),
        ("2/listings/2", {"view_count": 1}, "Aufrufe"),
        ("2/listings/2", {"watcher_count": 1}, "Beobachter"),
    ],
)
async def test_accept_refuses_when_the_reason_is_gone(sessions, ebay, http, path, body, word):
    """F3: Der offene Vorschlag ueberlebt die Aenderung, gesenkt wird trotzdem nicht."""
    await _seed(sessions, suggested=190.0)
    changed = await http.patch(path, json=body)
    assert changed.status_code == 200, changed.text
    response = await http.post("2/listings/2/suggestion/accept?confirm_ebay=true")
    assert response.status_code == 400 and word in response.json()["detail"]
    assert (await _listing(sessions, 2)).current_price == 200.0
    assert ebay.pushes == [] and await _changes(sessions, 2) == []
