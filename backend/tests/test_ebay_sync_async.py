"""eBay-Verkaufsabgleich ueber den Celery-Einstieg und eine echte AsyncSession (#70).

`item.listings` wurde im Abgleich lazy nachgeladen (MissingGreenlet), jeder
Vollverkauf brach ab. Der synchrone `_AsyncSessionAdapter` in
`test_ebay_listing.py` laedt still nach und verdeckt das.
"""

from datetime import date
from functools import partial

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Base
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import Listing, ListingStatus
from app.services import ebay_api
from app.services.ebay_api import EbayClient, EbayConfig
from app.tasks import ebay_sync
from tests.test_ebay_listing import CONFIG, FakeEbay, _order

SKU = "LA-S-1-1"


@pytest.fixture
async def sessions(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sync.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    # Gleiche Optionen wie app.models.base.async_session.
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def messages():
    return []


@pytest.fixture
def fake(monkeypatch, sessions, messages):
    """Der Task laeuft unveraendert; ersetzt sind nur DB, eBay-Server und Telegram."""
    server = FakeEbay()
    server.offers["O1"] = {"sku": SKU}
    server.published.add("O1")

    async def _notify(text):
        messages.append(text)
        return True

    monkeypatch.setattr(ebay_sync, "async_session", sessions)
    monkeypatch.setattr(ebay_sync, "is_configured", lambda: True)
    monkeypatch.setattr(EbayConfig, "from_settings", lambda: CONFIG)
    monkeypatch.setattr(ebay_sync, "EbayClient", partial(EbayClient, transport=httpx.MockTransport(server.handler)))
    monkeypatch.setattr(ebay_sync, "_notify", _notify)
    ebay_api.clear_token_cache()
    yield server
    ebay_api.clear_token_cache()


async def _add_item(sessions, *, quantity=1, status=InventoryStatus.HOLDING, others=()) -> None:
    async with sessions() as session:
        session.add(
            InventoryItem(
                set_number="75192",
                set_name="Millennium Falcon",
                buy_price=500.0,
                buy_shipping=0.0,
                buy_date=date(2026, 1, 10),
                quantity=quantity,
                status=status.value,
                listings=[
                    Listing(
                        platform="EBAY",
                        status=ListingStatus.ACTIVE.value,
                        price_type="FIXED",
                        current_price=620.0,
                        ebay_sku=SKU,
                        ebay_offer_id="O1",
                        ebay_listing_id="110551234567",
                    ),
                    *others,
                ],
            )
        )
        await session.commit()


async def _rows(sessions, model) -> list[dict]:
    """Gespeicherter Stand aus einer frischen Session, alle Spalten."""
    async with sessions() as session:
        found = (await session.execute(select(model).order_by(model.id))).scalars().all()
        return [{column.key: getattr(row, column.key) for column in model.__table__.columns} for row in found]


async def test_full_sale_is_stored_and_a_second_run_changes_nothing(sessions, fake, messages):
    await _add_item(sessions)
    fake.orders = [_order(SKU)]

    outcome = await ebay_sync._sync_async()

    assert (outcome["sold"], outcome["errors"], outcome["notified"]) == (1, 0, True)
    [item], [listing] = await _rows(sessions, InventoryItem), await _rows(sessions, Listing)
    assert item["status"] == InventoryStatus.SOLD.value
    assert (item["sell_price"], item["sell_date"], item["sell_platform"]) == (620.0, date(2026, 11, 1), "eBay")
    assert item["realized_profit"] is not None
    assert listing["status"] == ListingStatus.SOLD.value

    again = await ebay_sync._sync_async()

    assert (again["sold"], again["partial"], again["withdrawn"], again["notified"]) == (0, 0, 0, False)
    assert await _rows(sessions, InventoryItem) == [item]
    assert await _rows(sessions, Listing) == [listing]
    assert len(messages) == 1
    assert fake.withdrawn == []


async def test_full_sale_reports_the_open_kleinanzeigen_ad(sessions, fake, messages):
    url = "https://www.kleinanzeigen.de/s-anzeige/x/1"
    ad = Listing(
        platform="KLEINANZEIGEN", status=ListingStatus.ACTIVE.value, price_type="VB", current_price=650.0, url=url
    )
    await _add_item(sessions, others=[ad])
    fake.orders = [_order(SKU)]

    await ebay_sync._sync_async()

    assert [x["status"] for x in await _rows(sessions, InventoryItem)] == [InventoryStatus.SOLD.value]
    assert {x["platform"]: x["status"] for x in await _rows(sessions, Listing)} == {
        "EBAY": ListingStatus.SOLD.value,
        "KLEINANZEIGEN": ListingStatus.ACTIVE.value,
    }
    assert url in messages[0]


async def test_the_other_branches_load_everything_they_read(sessions, fake, messages):
    """Teilverkauf, Doppelverkauf und Zurueckziehen lesen `item`, aber keine weiteren Relationen."""
    await _add_item(sessions, quantity=3)
    fake.orders = [_order(SKU)]
    assert (await ebay_sync._sync_async())["partial"] == 1

    async with sessions() as session:
        (await session.execute(select(InventoryItem))).scalar_one().status = InventoryStatus.SOLD.value
        await session.commit()
    fake.orders = []
    assert (await ebay_sync._sync_async())["withdrawn"] == 1
    assert fake.withdrawn == ["O1"]

    async with sessions() as session:
        (await session.execute(select(Listing))).scalar_one().status = ListingStatus.ACTIVE.value
        await session.commit()
    fake.orders = [_order(SKU)]
    assert (await ebay_sync._sync_async())["notified"]
    assert "Doppelt verkauft" in messages[-1]
