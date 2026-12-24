"""Verkauft auf A, noch offen auf B: die Antwort muss das offene Listing nennen (#66).

Laeuft bewusst ueber eine echte AsyncSession: Der Fehler war ein Lazy-Load von
`Listing.price_changes` nach dem Commit (MissingGreenlet). Eine synchrone
Session laedt still nach und wuerde ihn verdecken.
"""

from datetime import UTC, date, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.routes.inventory import router
from app.models import Base, get_session
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import Listing, ListingPriceChange, ListingStatus


@pytest.fixture
async def sessions(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sell.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    # Gleiche Optionen wie app.models.base.async_session.
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def client(sessions):
    async def _session():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(router, prefix="/inventory")
    app.dependency_overrides[get_session] = _session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def _item_with_two_open_listings(sessions) -> int:
    async with sessions() as session:
        item = InventoryItem(
            set_number="75192",
            set_name="Millennium Falcon",
            buy_price=500.0,
            buy_date=date(2026, 1, 10),
            status=InventoryStatus.HOLDING.value,
            listings=[
                Listing(
                    platform="KLEINANZEIGEN",
                    status=ListingStatus.ACTIVE.value,
                    price_type="VB",
                    current_price=700.0,
                ),
                Listing(
                    platform="EBAY",
                    status=ListingStatus.DRAFT.value,
                    price_type="FIXED",
                    current_price=720.0,
                    price_changes=[
                        ListingPriceChange(
                            changed_at=datetime(2026, 12, 1, tzinfo=UTC), old_price=750.0, new_price=720.0
                        )
                    ],
                ),
            ],
        )
        session.add(item)
        await session.commit()
        return item.id


@pytest.mark.parametrize(
    ("sell_platform", "still_open"),
    [("Kleinanzeigen", ["EBAY"]), ("Flohmarkt", ["EBAY", "KLEINANZEIGEN"])],
)
async def test_sell_answers_with_the_listings_that_are_still_open(sessions, client, sell_platform, still_open):
    item_id = await _item_with_two_open_listings(sessions)

    response = await client.post(
        f"/inventory/{item_id}/sell", json={"sell_price": 690.0, "sell_platform": sell_platform}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == item_id
    assert body["status"] == "SOLD"
    listings = {x["platform"]: x for x in body["listings"]}
    assert sorted(listings) == still_open
    assert listings["EBAY"]["status"] == "DRAFT"
    assert [x["new_price"] for x in listings["EBAY"]["price_changes"]] == [720.0]

    async with sessions() as session:
        stored = (await session.execute(select(Listing).where(Listing.item_id == item_id))).scalars()
        assert sorted(x.platform for x in stored if x.status != ListingStatus.SOLD.value) == still_open
