"""eBay-Verkaufsabgleich ueber den Celery-Einstieg und eine echte AsyncSession (#70).

`item.listings` wurde im Abgleich lazy nachgeladen (MissingGreenlet), jeder
Vollverkauf brach ab. Der synchrone `_AsyncSessionAdapter` in
`test_ebay_listing.py` laedt still nach und verdeckt das.

Unten dieselbe Umgebung ueber die HTTP-Routen: Beenden vor dem Abgleich und
Mengenaenderung bei laufendem Angebot (#71).
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.routes import inventory as inventory_routes
from app.api.routes import listings as listing_routes
from app.models import Base, get_session
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.inventory_photo import InventoryPhoto
from app.models.listing import Listing, ListingStatus
from app.services import ebay_api
from app.services.ebay_api import EbayClient, EbayConfig
from app.tasks import ebay_sync
from app.tools import ebay_setup
from tests.test_ebay_listing import CONFIG, FakeEbay, _order

SKU = "LA-S-1-1"
ITEM = "/inventory/1"
END = "/inventory/1/listings/1/end?confirm_ebay=true"


@pytest.fixture
async def sessions(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sync.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _no_fsync(dbapi_connection, _record):  # Wegwerf-Datei; sonst 1,5 s je Test fuers Anlegen
        dbapi_connection.execute("PRAGMA synchronous=OFF")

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
    fake_client = partial(EbayClient, transport=httpx.MockTransport(server.handler))

    async def _notify(text):
        messages.append(text)
        return True

    monkeypatch.setattr(ebay_sync, "async_session", sessions)
    monkeypatch.setattr(ebay_sync, "is_configured", lambda: True)
    monkeypatch.setattr(EbayConfig, "from_settings", lambda: CONFIG)
    for module in (ebay_sync, listing_routes, ebay_setup):
        monkeypatch.setattr(module, "EbayClient", fake_client)
    monkeypatch.setattr(ebay_sync, "_notify", _notify)
    ebay_api.clear_token_cache()
    yield server
    ebay_api.clear_token_cache()


@pytest.fixture
async def http(monkeypatch, sessions, fake, tmp_path):
    """Die echten Routen, je Aufruf eine eigene AsyncSession wie in der App."""

    async def _session():
        async with sessions() as session:
            yield session

    monkeypatch.setattr(inventory_routes, "PHOTO_STORAGE_ROOT", tmp_path / "photos")
    app = FastAPI()
    app.include_router(inventory_routes.router, prefix="/inventory")
    app.include_router(listing_routes.router, prefix="/inventory")
    app.dependency_overrides[get_session] = _session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def _add_item(sessions, *, quantity=1, status=InventoryStatus.HOLDING, others=()) -> None:
    async with sessions() as session:
        session.add(
            InventoryItem(
                set_number="75192",
                set_name="Millennium Falcon",
                buy_price=100.0,
                buy_shipping=0.0,
                buy_date=date(2026, 1, 10),
                quantity=quantity,
                location_box="B01",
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

    assert (outcome["sold"], outcome["notified"]) == (1, True)
    [item], [listing] = await _rows(sessions, InventoryItem), await _rows(sessions, Listing)
    assert item["status"] == InventoryStatus.SOLD.value
    assert (item["sell_price"], item["sell_date"], item["sell_platform"]) == (620.0, date(2026, 11, 1), "eBay")
    assert item["realized_profit"] is not None
    assert listing["status"] == ListingStatus.SOLD.value

    again = await ebay_sync._sync_async()

    assert (again["sold"], again["partial"], again["still_running"], again["notified"]) == (0, 0, 0, False)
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
    """Teilverkauf, Doppelverkauf und „laeuft noch“ lesen `item`, aber keine weiteren Relationen."""
    await _add_item(sessions, quantity=3)
    fake.orders = [_order(SKU)]
    assert (await ebay_sync._sync_async())["partial"] == 1

    async with sessions() as session:
        (await session.execute(select(InventoryItem))).scalar_one().status = InventoryStatus.SOLD.value
        await session.commit()
    fake.orders = []
    assert (await ebay_sync._sync_async())["still_running"] == 1
    assert fake.withdrawn == []

    async with sessions() as session:
        (await session.execute(select(Listing))).scalar_one().status = ListingStatus.ACTIVE.value
        await session.commit()
    fake.orders = [_order(SKU)]
    assert (await ebay_sync._sync_async())["notified"]
    assert "Doppelt verkauft" in messages[-1]


# ── Beenden vor dem Abgleich (#71) ───────────────────────────────────


async def test_order_then_end_then_sync_books_the_sale_once(sessions, fake, messages, http):
    """Bestellt und vor dem naechsten Abgleich beendet: Der Posten blieb frueher als unverkauft im Bestand."""
    await _add_item(sessions)
    fake.orders = [_order(SKU)]

    ended = await http.post(END)

    assert (ended.status_code, ended.json()["status"]) == (200, ListingStatus.SOLD.value)
    assert ended.json()["sync_message"].startswith("✅ Auf eBay verkauft: 75192 Millennium Falcon für 620,00 €")
    assert messages == [ended.json()["sync_message"]]
    assert fake.withdrawn == ["O1"]
    [item], [listing] = await _rows(sessions, InventoryItem), await _rows(sessions, Listing)
    assert (item["status"], item["sell_price"], item["sell_platform"]) == ("SOLD", 620.0, "eBay")
    assert listing["status"] == ListingStatus.SOLD.value

    assert (await ebay_sync._sync_async())["notified"] is False

    assert await _rows(sessions, InventoryItem) == [item]
    assert await _rows(sessions, Listing) == [listing]


async def test_orders_are_read_after_the_offer_is_withdrawn(sessions, fake, http):
    """Umgekehrt koennte zwischen Abfrage und Zurueckziehen noch jemand kaufen."""
    await _add_item(sessions)

    ended = await http.post(END)

    assert (ended.json()["status"], ended.json()["sync_message"]) == (ListingStatus.ENDED.value, None)
    paths = fake.paths()
    assert paths.index("/sell/inventory/v1/offer/O1/withdraw") < paths.index("/sell/fulfillment/v1/order")


async def test_partial_sale_is_reported_on_ending_and_the_rest_stays_in_stock(sessions, fake, messages, http):
    """Die gemeldete Bestellung darf nach dem Aufteilen nicht das Reststueck als verkauft buchen."""
    await _add_item(sessions, quantity=2)
    fake.orders = [_order(SKU)]

    ended = await http.post(END)

    assert ended.json()["status"] == ListingStatus.ENDED.value
    assert "1 von 2 verkauft" in ended.json()["sync_message"]
    assert (await http.post(f"{ITEM}/split", json={"split_quantity": 1})).status_code == 200
    assert (await ebay_sync._sync_async())["notified"] is False
    stock = [(x["status"], x["quantity"]) for x in await _rows(sessions, InventoryItem)]
    assert stock == [(InventoryStatus.HOLDING.value, 1)] * 2
    assert len(messages) == 1


async def test_unreadable_orders_keep_the_listing_open_until_the_retry(sessions, fake, messages, http):
    await _add_item(sessions, quantity=2)
    fake.orders = [_order(SKU, qty=2)]
    fake.fail["/fulfillment/v1/order"] = (500, {"errors": [{"errorId": 30500, "message": "Systemfehler"}]})

    failed = await http.post(END)

    assert failed.status_code == 502
    assert "Systemfehler" in failed.json()["detail"] and "noch einmal beenden" in failed.json()["detail"]
    assert [x["status"] for x in await _rows(sessions, Listing)] == [ListingStatus.ACTIVE.value]
    # Solange die Bestellungen unbekannt sind, laesst sich der Posten weder teilen noch loeschen.
    assert (await http.post(f"{ITEM}/split", json={"split_quantity": 1})).status_code == 409
    assert (await http.delete(ITEM)).status_code == 409

    fake.fail.clear()
    assert (await http.post(END)).json()["status"] == ListingStatus.SOLD.value
    assert fake.withdrawn == ["O1"]
    assert len(messages) == 1


@pytest.mark.parametrize(
    ("sold_by_hand", "expected"),
    [(False, "noch im Bestand"), (True, "schon als verkauft eingetragen (eBay)")],
)
async def test_order_that_shows_up_after_ending_is_reported_once(
    sessions, fake, messages, http, sold_by_hand, expected
):
    """eBay zeigt Bestellungen mit Verzoegerung. Nach dem Beenden kann der Posten geteilt oder
    von Hand verkauft sein, darum meldet der Abgleich nur noch und bucht nicht."""
    await _add_item(sessions)
    assert (await http.post(END)).json()["status"] == ListingStatus.ENDED.value
    if sold_by_hand:
        sale = {"sell_price": 620.0, "sell_platform": "eBay"}
        assert (await http.post(f"{ITEM}/sell", json=sale)).status_code == 200
    before = await _rows(sessions, InventoryItem), await _rows(sessions, Listing)
    fake.orders = [_order(SKU)]

    assert (await ebay_sync._sync_async())["after_end"] == 1
    assert (await ebay_sync._sync_async())["after_end"] == 0

    [message] = messages
    assert "eBay-Bestellung 12-34567-89012" in message and expected in message
    assert "Doppelt verkauft" not in message
    assert (await _rows(sessions, InventoryItem), await _rows(sessions, Listing)) == before


async def test_a_sync_running_at_the_same_time_keeps_its_booking(monkeypatch, sessions, fake, messages, http):
    """Der Abgleich bucht den Verkauf, waehrend „Beenden“ noch auf eBay wartet."""
    await _add_item(sessions)
    fake.orders = [_order(SKU)]
    withdraw = EbayClient.withdraw_offer

    async def _withdraw_while_the_sync_runs(client, offer_id):
        await withdraw(client, offer_id)
        await ebay_sync._sync_async()

    monkeypatch.setattr(EbayClient, "withdraw_offer", _withdraw_while_the_sync_runs)

    ended = await http.post(END)

    assert (ended.status_code, ended.json()["status"]) == (200, ListingStatus.SOLD.value)
    assert [x["status"] for x in await _rows(sessions, Listing)] == [ListingStatus.SOLD.value]
    assert len(messages) == 1


async def test_offers_that_ended_long_ago_are_not_checked(sessions, fake):
    await _add_item(sessions)
    async with sessions() as session:
        listing = (await session.execute(select(Listing))).scalar_one()
        listing.status = ListingStatus.ENDED.value
        listing.updated_at = datetime.now(UTC) - timedelta(days=31)
        await session.commit()

    assert (await ebay_sync._sync_async())["orders_seen"] == 0
    assert fake.calls == []


async def test_ending_one_offer_leaves_other_listings_alone(sessions, fake, messages, http):
    """Beenden prueft nur das eigene Angebot; den Rest holt der Abgleich."""
    await _add_item(sessions)
    async with sessions() as session:
        other = Listing(
            platform="EBAY",
            status=ListingStatus.ACTIVE.value,
            price_type="FIXED",
            ebay_sku="LA-S-2-2",
            ebay_offer_id="O2",
        )
        session.add(InventoryItem(set_number="10497", set_name="Galaxy", buy_date=date(2026, 2, 1), listings=[other]))
        await session.commit()
    fake.orders = [_order("LA-S-2-2")]

    assert (await http.post(END)).json()["sync_message"] is None

    assert [x["status"] for x in await _rows(sessions, Listing)] == ["ENDED", "ACTIVE"]
    assert (await ebay_sync._sync_async())["sold"] == 1


async def test_ending_an_ad_posted_by_hand_does_not_call_ebay(sessions, fake, http):
    ad = Listing(platform="KLEINANZEIGEN", status=ListingStatus.ACTIVE.value, price_type="VB")
    await _add_item(sessions, others=[ad])

    ended = await http.post("/inventory/1/listings/2/end")

    assert (ended.status_code, ended.json()["status"]) == (200, ListingStatus.ENDED.value)
    assert ended.json()["sync_message"] is None
    assert fake.calls == []


async def test_end_command_books_and_reports_like_the_button(monkeypatch, sessions, fake, messages):
    monkeypatch.setattr("app.models.base.async_session", sessions)
    await _add_item(sessions)
    fake.orders = [_order(SKU)]

    text = await ebay_setup._with_listing(SimpleNamespace(command="end", listing_id=1, confirm=True))

    assert "beendet" in text and "Auf eBay verkauft" in text
    assert [x["status"] for x in await _rows(sessions, InventoryItem)] == [InventoryStatus.SOLD.value]
    assert len(messages) == 1


# ── Menge bei laufendem Angebot (#71) ────────────────────────────────


@pytest.mark.parametrize("quantity", [1, 3])
async def test_quantity_is_locked_while_the_ebay_offer_runs(sessions, fake, http, quantity):
    """Der Abgleich vergleicht mit dem Bestand, eBay verkauft die eingestellte Menge: Beides muss gleich bleiben."""
    await _add_item(sessions, quantity=2)

    rejected = await http.patch(ITEM, json={"quantity": quantity, "notes": "neu"})

    assert rejected.status_code == 409
    assert rejected.json()["detail"] == "Läuft auf eBay — erst das eBay-Angebot beenden, dann die Menge ändern"
    [item] = await _rows(sessions, InventoryItem)
    assert (item["quantity"], item["notes"]) == (2, None)

    assert (await http.post(END)).status_code == 200
    assert (await http.patch(ITEM, json={"quantity": quantity})).json()["quantity"] == quantity


async def test_other_fields_stay_editable_while_the_ebay_offer_runs(sessions, fake, http):
    """Das Formular schickt die Menge immer mit, auch unveraendert."""
    await _add_item(sessions, quantity=2)

    saved = await http.patch(ITEM, json={"quantity": 2, "notes": "Karton leicht gedrückt"})

    assert saved.status_code == 200
    assert (saved.json()["quantity"], saved.json()["notes"]) == (2, "Karton leicht gedrückt")


# ── Bestaetigung und Testmodus ueber die echten Adressen (#49) ───────


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "", {"current_price": 600.0}),
        ("POST", "/end", None),
        ("POST", "/suggestion/accept", None),
        ("POST", "/ebay/tracking", {"tracking_number": "H1", "carrier": "Hermes"}),
    ],
)
async def test_write_routes_ask_for_confirm_ebay(sessions, fake, http, method, path, body):
    await _add_item(sessions)
    async with sessions() as session:
        (await session.execute(select(Listing))).scalar_one().suggested_price = 585.0
        await session.commit()
    before = await _rows(sessions, Listing)
    url = f"/inventory/1/listings/1{path}"

    refused = await http.request(method, url, json=body)

    assert (refused.status_code, "Bestätigung" in refused.json()["detail"]) == (409, True)
    assert fake.calls == []
    assert await _rows(sessions, Listing) == before

    await http.request(method, url, json=body, params={"confirm_ebay": "true"})
    assert fake.calls != []


async def test_double_sale_with_pieces_left_keeps_the_offer_endable(sessions, fake, messages, http):
    """Menge 3 anderswo verkauft, eBay verkauft davon eins: Die uebrigen zwei stehen dort noch zum Kauf."""
    await _add_item(sessions, quantity=3, status=InventoryStatus.SOLD)
    fake.orders = [_order(SKU)]

    await ebay_sync._sync_async()

    assert "Doppelt verkauft" in messages[0] and "eBay-Angebot läuft noch" in messages[0]
    assert [x["status"] for x in await _rows(sessions, Listing)] == [ListingStatus.ACTIVE.value]
    assert (await http.post(END)).status_code == 200
    assert fake.withdrawn == ["O1"]
    assert [x["status"] for x in await _rows(sessions, Listing)] == [ListingStatus.SOLD.value]


async def test_publish_without_confirm_ebay_sends_nothing(monkeypatch, sessions, fake, http, tmp_path):
    await _draft_with_photo(monkeypatch, sessions, tmp_path)

    refused = await http.post("/inventory/1/listings/1/ebay/publish")

    assert (refused.status_code, "Bestätigung" in refused.json()["detail"]) == (409, True)
    assert fake.calls == []


async def _draft_with_photo(monkeypatch, sessions, tmp_path) -> None:
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", tmp_path)
    (tmp_path / "1").mkdir()
    Image.new("RGB", (40, 30), "red").save(tmp_path / "1" / "p.jpg")
    await _add_item(sessions)
    async with sessions() as session:
        listing = (await session.execute(select(Listing))).scalar_one()
        listing.status, listing.title, listing.body = ListingStatus.DRAFT.value, "LEGO 75192", "Text"
        listing.ebay_sku = listing.ebay_offer_id = listing.ebay_listing_id = None
        item = (await session.execute(select(InventoryItem))).scalar_one()
        item.condition = "NEW_SEALED"
        session.add(InventoryPhoto(item_id=1, filename="p.jpg", sort_order=0))
        await session.commit()


async def test_dry_run_publish_leaves_the_stored_draft_untouched(monkeypatch, sessions, fake, http, tmp_path):
    monkeypatch.setattr(EbayConfig, "from_settings", lambda: replace(CONFIG, dry_run=True))
    await _draft_with_photo(monkeypatch, sessions, tmp_path)
    before = await _rows(sessions, Listing)

    response = await http.post("/inventory/1/listings/1/ebay/publish")

    assert response.status_code == 200
    assert response.json()["status"] == ListingStatus.DRAFT.value
    assert response.json()["dry_run_payload"]["offer"]["pricingSummary"]["price"]["value"] == "620.00"
    assert fake.calls == []
    assert await _rows(sessions, Listing) == before


@pytest.mark.parametrize(("platform", "expected"), [("eBay", 1), ("Kleinanzeigen", None)])
async def test_sales_history_names_the_listing_for_the_tracking_number(sessions, fake, http, platform, expected):
    """Verkaufte Posten stehen nur noch unter „Verkäufe“; dort meldet Sebastian die Sendungsnummer."""
    await _add_item(sessions)
    assert (await http.post(END)).status_code == 200
    assert (await http.post(f"{ITEM}/sell", json={"sell_price": 620.0, "sell_platform": platform})).status_code == 200

    [sold] = (await http.get("/inventory/history")).json()

    assert sold["ebay_tracking_listing_id"] == expected
