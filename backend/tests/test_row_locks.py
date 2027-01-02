"""Zeilensperre fuer Posten und Listing in den schreibenden Routen (#114).

Braucht Postgres wie `test_pricing_concurrency.py`: SQLite kennt kein FOR UPDATE.
Ein Ablauf wird beim eBay-Aufruf angehalten, die anderen laufen in der Zeit an.
"""

import asyncio
import json
from base64 import b64encode
from datetime import date
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from sqlalchemy import func, select

from app.ai import AIProviderError
from app.api.routes import inventory as inventory_routes
from app.api.routes import listings as listing_routes
from app.models import DealFeedback, LegoSet, ValuationRun
from app.models.inventory import InventoryItem
from app.models.inventory_photo import InventoryPhoto
from app.models.listing import Listing
from app.services import ebay_listing, listing_prepare
from app.services.ebay_api import EbayClient, EbayConfig
from app.tasks import ebay_sync
from app.tasks.celery_app import celery_app
from app.tools import ebay_setup
from tests.test_ebay_listing import CONFIG, FakeEbay, _fresh_token_cache, _order
from tests.test_pricing_concurrency import WAIT, http, pytestmark, sessions

__all__ = ["_fresh_token_cache", "http", "pytestmark", "sessions"]  # Fixtures und Postgres-Bedingung

SKU = "LA-S-1-1"
ORDERS = "/sell/fulfillment/v1/order"
LISTING = "1/listings/1"
PUBLISH = f"{LISTING}/ebay/publish?confirm_ebay=true"
TRACKING = f"{LISTING}/ebay/tracking?confirm_ebay=true"
KLEINANZEIGEN = {"sell_price": 140, "sell_platform": "Kleinanzeigen"}


class Ebay(FakeEbay):
    """Fuehrt Preis und Sendungen mit und haelt den ersten Aufruf von `hold` an."""

    def __init__(self):
        super().__init__()
        self.hold: str | None = None
        self.started = asyncio.Event()
        self.go_on = asyncio.Event()
        self.shipments: list[dict] = []

    async def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.hold and self.hold in f"{request.method} {path}":
            self.hold = None
            self.started.set()
            await self.go_on.wait()
        if path.endswith("/shipping_fulfillment"):
            if request.method == "GET":
                return httpx.Response(200, json={"fulfillments": list(self.shipments)})
            body = json.loads(request.content)
            self.shipments.append({"shipmentTrackingNumber": body["trackingNumber"], "lineItems": body["lineItems"]})
            return httpx.Response(201)
        if path.endswith("/bulk_update_price_quantity"):
            [offer] = json.loads(request.content)["requests"][0]["offers"]
            self.offers[offer["offerId"]]["pricingSummary"] = {"price": offer["price"]}
        return self.handler(request)


def _no_ai():
    raise AIProviderError("KI aus")


@pytest.fixture
def messages():
    return []


@pytest.fixture
def ebay(monkeypatch, sessions, messages, tmp_path):
    server = Ebay()
    client = partial(EbayClient, transport=httpx.MockTransport(server.answer))

    async def _notify(text):
        messages.append(text)
        return True

    monkeypatch.setattr(EbayConfig, "from_settings", lambda: CONFIG)
    monkeypatch.setattr("app.models.base.async_session", sessions)
    monkeypatch.setattr(ebay_sync, "async_session", sessions)
    monkeypatch.setattr(ebay_sync, "is_configured", lambda: True)
    monkeypatch.setattr(ebay_sync, "_notify", _notify)
    for module in (ebay_sync, listing_routes, ebay_setup):
        monkeypatch.setattr(module, "EbayClient", client)
    monkeypatch.setattr(listing_prepare, "get_provider", _no_ai)
    for module in (inventory_routes, listing_routes):
        monkeypatch.setattr(module, "PHOTO_STORAGE_ROOT", tmp_path)
    return server


async def _seed(sessions, tmp_path, *, quantity=1, status="ACTIVE", photos=1):
    """Posten 1 mit eBay-Listing 1 zu 100 EUR, laufend oder als Entwurf."""
    (tmp_path / "1").mkdir()
    api = {} if status == "DRAFT" else {"ebay_sku": SKU, "ebay_offer_id": "O1", "ebay_listing_id": "110551234567"}
    async with sessions() as session:
        session.add(LegoSet(set_number="75192", set_name="Millennium Falcon", theme="Star Wars", release_year=2017))
        session.add(
            InventoryItem(
                set_number="75192", set_name="Millennium Falcon", buy_price=50.0, buy_shipping=0.0,
                buy_date=date(2026, 1, 10), condition="NEW_SEALED", quantity=quantity, location_box="B01",
                status="HOLDING",
            )
        )
        await session.flush()
        session.add(
            Listing(
                item_id=1, platform="EBAY", status=status, price_type="FIXED", current_price=100.0,
                title="LEGO 75192", body="Text", **api,
            )
        )
        for n in range(photos):
            Image.new("RGB", (40, 30), "red").save(tmp_path / "1" / f"{n}.jpg")
            session.add(InventoryPhoto(item_id=1, filename=f"{n}.jpg", sort_order=n))
        await session.commit()


async def _all(sessions, model):
    async with sessions() as session:
        return list((await session.execute(select(model).order_by(model.id))).scalars())


async def _while_held(ebay, flow, *clicks):
    """`flow` beim eBay-Aufruf anhalten, `clicks` ausloesen, dann weiterlaufen lassen.

    Liefert, welche Klicks schon vorher fertig waren, das Ergebnis des Ablaufs und die Antworten."""
    held = asyncio.create_task(flow)
    await asyncio.wait_for(ebay.started.wait(), WAIT)
    clicked = [asyncio.create_task(click) for click in clicks]
    done, _ = await asyncio.wait(clicked, timeout=0.5)
    early = [task in done for task in clicked]
    ebay.go_on.set()
    result = await asyncio.wait_for(held, WAIT)
    return early, result, await asyncio.wait_for(asyncio.gather(*clicked), WAIT)


# ── Einstellen ──────────────────────────────────────────────────────

CLICKS = {
    "Preis": ("PATCH", f"{LISTING}?confirm_ebay=true", {"current_price": 150}, 200),
    "Listing loeschen": ("DELETE", LISTING, None, 409),
    "Teilen": ("POST", "1/split", {"split_quantity": 1}, 409),
    "Menge": ("PATCH", "1", {"quantity": 5}, 409),
    "Posten loeschen": ("DELETE", "1", None, 409),
    "Adresse einfuegen": (
        "POST", f"{LISTING}/activate", {"url": "https://www.ebay.de/itm/1", "current_price": 150}, 400,
    ),
    "Als eingestellt markieren": ("POST", "1/listings", {"platform": "EBAY", "current_price": 150}, 400),
    "Vorbereiten": ("POST", "1/listings/prepare", {"platform": "EBAY", "price": 150}, 409),
    "Zweites Einstellen": ("POST", PUBLISH, None, 400),
}


async def _assert_app_equals_ebay(sessions, ebay, *, price):
    [item] = await _all(sessions, InventoryItem)
    [listing] = await _all(sessions, Listing)
    [(offer_id, offer)] = ebay.offers.items()
    assert ebay.published == {offer_id} == {listing.ebay_offer_id}
    assert listing.status == "ACTIVE"
    assert listing.current_price == float(offer["pricingSummary"]["price"]["value"]) == price
    assert item.quantity == offer["availableQuantity"] == 3


@pytest.mark.parametrize("name", CLICKS)
async def test_a_click_waits_for_the_running_publish(sessions, ebay, http, tmp_path, name):
    await _seed(sessions, tmp_path, quantity=3, status="DRAFT")
    method, path, body, expected = CLICKS[name]
    ebay.hold = "/publish"
    early, published, [answer] = await _while_held(ebay, http.post(PUBLISH), http.request(method, path, json=body))

    assert early == [False]
    assert published.status_code == 200, published.text
    assert answer.status_code == expected, answer.text
    await _assert_app_equals_ebay(sessions, ebay, price=150.0 if name == "Preis" else 100.0)


async def test_all_clicks_together_wait_for_the_running_publish(sessions, ebay, http, tmp_path):
    await _seed(sessions, tmp_path, quantity=3, status="DRAFT")
    five = list(CLICKS.values())[:5]
    ebay.hold = "/publish"
    early, published, answers = await _while_held(
        ebay, http.post(PUBLISH), *(http.request(method, path, json=body) for method, path, body, _ in five)
    )
    assert not any(early) and published.status_code == 200
    assert [a.status_code for a in answers] == [expected for *_, expected in five]
    await _assert_app_equals_ebay(sessions, ebay, price=150.0)


async def test_publish_from_the_command_line_holds_the_same_lock(sessions, ebay, http, tmp_path):
    await _seed(sessions, tmp_path, quantity=3, status="DRAFT")
    ebay.hold = "/publish"
    command = ebay_setup._with_listing(SimpleNamespace(command="publish", listing_id=1, confirm=True))
    early, _url, [answer] = await _while_held(ebay, command, http.post("1/split", json={"split_quantity": 1}))
    assert early == [False] and answer.status_code == 409
    await _assert_app_equals_ebay(sessions, ebay, price=100.0)


async def test_a_failed_publish_releases_the_lock(sessions, ebay, http, tmp_path):
    await _seed(sessions, tmp_path, quantity=3, status="DRAFT")
    ebay.hold = ebay.network_error = "/publish"
    early, published, [answer] = await _while_held(ebay, http.post(PUBLISH), http.patch("1", json={"notes": "x"}))
    assert early == [False]
    assert (published.status_code, answer.status_code) == (502, 200)


async def test_the_official_image_waits_for_the_running_publish(monkeypatch, sessions, ebay, http, tmp_path):
    """Sonst stuende der Bildhinweis im Text der App, aber nicht auf eBay."""
    await _seed(sessions, tmp_path, quantity=3, status="DRAFT")
    image = SimpleNamespace(source="Rebrickable", url="https://cdn.rebrickable.com/1.jpg")

    async def _fetch(*_args):
        return (tmp_path / "1" / "0.jpg").read_bytes(), image

    monkeypatch.setattr(inventory_routes, "get_catalog", lambda: SimpleNamespace(is_mock=False))
    monkeypatch.setattr(inventory_routes, "fetch_official_image", _fetch)
    ebay.hold = "/publish"
    early, _published, [answer] = await _while_held(ebay, http.post(PUBLISH), http.post("1/photos/official"))
    assert early == [False] and answer.status_code == 200, answer.text
    [listing] = await _all(sessions, Listing)
    assert (listing.status, listing.body) == ("ACTIVE", "Text")


# ── KI-Texte ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("path", "body"),
    [(f"{LISTING}/refresh-text", None), ("1/listings/prepare", {"platform": "EBAY", "price": 120})],
)
async def test_a_sale_does_not_wait_for_the_ai_text(monkeypatch, sessions, ebay, http, tmp_path, path, body):
    await _seed(sessions, tmp_path, status="DRAFT")

    async def _slow_text(*_args, **_kwargs):
        ebay.started.set()
        await ebay.go_on.wait()
        return SimpleNamespace(title="Neu", body="Neu", platform_category=None)

    for module in (listing_routes, listing_prepare):
        monkeypatch.setattr(module, "write_text", _slow_text)
    early, answer, [sale] = await _while_held(ebay, http.post(path, json=body), http.post("1/sell", json=KLEINANZEIGEN))
    assert early == [True] and sale.status_code == 200
    assert answer.status_code == 409, answer.text
    [listing] = await _all(sessions, Listing)
    assert (listing.title, listing.current_price) == ("LEGO 75192", 100.0)


@pytest.mark.parametrize(
    ("path", "body", "price"),
    [(f"{LISTING}/refresh-text", None, 100.0), ("1/listings/prepare", {"platform": "EBAY", "price": 120}, 120.0)],
)
async def test_an_undisturbed_ai_text_is_stored(monkeypatch, sessions, ebay, http, tmp_path, path, body, price):
    await _seed(sessions, tmp_path, status="DRAFT")

    async def _text(*_args, **_kwargs):
        return SimpleNamespace(title="Neu", body="Neu", platform_category=None)

    for module in (listing_routes, listing_prepare):
        monkeypatch.setattr(module, "write_text", _text)
    answer = await http.post(path, json=body)
    assert answer.status_code == 200, answer.text
    [listing] = await _all(sessions, Listing)
    assert (listing.title, listing.current_price) == ("Neu", price)


@pytest.mark.parametrize(
    ("path", "body"),
    [(f"{LISTING}/refresh-text", None), ("1/listings/prepare", {"platform": "EBAY", "price": 120})],
)
async def test_an_ai_text_for_an_outdated_condition_is_dropped(
    monkeypatch, sessions, ebay, http, tmp_path, path, body
):
    await _seed(sessions, tmp_path, status="DRAFT")

    async def _slow_text(*_args, **_kwargs):
        ebay.started.set()
        await ebay.go_on.wait()
        return SimpleNamespace(title="Neu", body="Neu", platform_category=None)

    for module in (listing_routes, listing_prepare):
        monkeypatch.setattr(module, "write_text", _slow_text)
    early, answer, [change] = await _while_held(
        ebay, http.post(path, json=body), http.patch("1", json={"condition": "USED_COMPLETE"})
    )
    assert early == [True] and change.status_code == 200, change.text
    assert answer.status_code == 409, answer.text
    assert (await _all(sessions, Listing))[0].title == "LEGO 75192"


# ── Verkaufsabgleich ────────────────────────────────────────────────


def _sold_on_ebay():
    return [_order(SKU, price="100.00")]


async def _stored_sale(sessions):
    [item] = await _all(sessions, InventoryItem)
    [listing] = await _all(sessions, Listing)
    return item.sell_price, item.sell_platform, listing.status


async def test_a_sale_during_the_order_query_stays(sessions, ebay, http, messages, tmp_path):
    await _seed(sessions, tmp_path)
    ebay.orders, ebay.hold = _sold_on_ebay(), ORDERS
    early, outcome, [answer] = await _while_held(ebay, ebay_sync._sync_async(), http.post("1/sell", json=KLEINANZEIGEN))

    assert early == [True] and answer.status_code == 200  # die Abfrage selbst sperrt nichts
    assert outcome["sold"] == 0
    assert await _stored_sale(sessions) == (140.0, "Kleinanzeigen", "SOLD")
    [message] = messages
    assert "Doppelt verkauft" in message


async def test_the_sync_waits_for_a_sale_in_progress(monkeypatch, sessions, ebay, http, messages, tmp_path):
    """Der Verkauf hat den Posten schon gesperrt, aber noch nicht gespeichert."""
    await _seed(sessions, tmp_path)
    ebay.orders = _sold_on_ebay()
    original = inventory_routes._find_matching_analysis

    async def _slow(item, session):
        ebay.started.set()
        await ebay.go_on.wait()
        return await original(item, session)

    monkeypatch.setattr(inventory_routes, "_find_matching_analysis", _slow)
    early, answer, [outcome] = await _while_held(ebay, http.post("1/sell", json=KLEINANZEIGEN), ebay_sync._sync_async())
    assert early == [False] and answer.status_code == 200 and outcome["sold"] == 0
    assert await _stored_sale(sessions) == (140.0, "Kleinanzeigen", "SOLD")
    [message] = messages
    assert "Doppelt verkauft" in message


async def test_a_sale_after_the_sync_is_refused_by_name(monkeypatch, sessions, ebay, http, messages, tmp_path):
    """Der Abgleich ist schneller: Der Klick wartet und nennt den ersten Verkauf."""
    await _seed(sessions, tmp_path)
    ebay.orders = _sold_on_ebay()
    original = ebay_listing._reported_partials

    async def _slow(session):  # laeuft nach dem Sperren der Treffer
        ebay.started.set()
        await ebay.go_on.wait()
        return await original(session)

    monkeypatch.setattr(ebay_listing, "_reported_partials", _slow)
    early, outcome, [answer] = await _while_held(ebay, ebay_sync._sync_async(), http.post("1/sell", json=KLEINANZEIGEN))
    assert early == [False] and outcome["sold"] == 1
    assert answer.status_code == 400 and "Doppelt verkauft: schon über eBay" in answer.json()["detail"]
    assert await _stored_sale(sessions) == (100.0, "eBay", "SOLD")
    assert await _all(sessions, DealFeedback) == []


async def test_ending_during_the_order_query_books_once(sessions, ebay, http, messages, tmp_path):
    """„Beenden“ findet die Bestellung zuerst; der Abgleich meldet sie nicht als Doppelverkauf."""
    await _seed(sessions, tmp_path)
    ebay.offers["O1"] = {"sku": SKU}
    ebay.published.add("O1")
    ebay.orders, ebay.hold = _sold_on_ebay(), ORDERS
    early, outcome, [answer] = await _while_held(
        ebay, ebay_sync._sync_async(), http.post(f"{LISTING}/end?confirm_ebay=true")
    )
    assert early == [True] and answer.status_code == 200 and answer.json()["status"] == "SOLD"
    assert outcome["sold"] == 0
    assert await _stored_sale(sessions) == (100.0, "eBay", "SOLD")
    [message] = messages
    assert "Auf eBay verkauft" in message


async def test_an_order_seen_only_by_the_sync_is_reported_after_the_end(sessions, ebay, http, messages, tmp_path):
    await _seed(sessions, tmp_path)
    ebay.offers["O1"] = {"sku": SKU}
    ebay.published.add("O1")
    ebay.hold = ORDERS

    async def _end():
        answer = await http.post(f"{LISTING}/end?confirm_ebay=true")
        ebay.orders = _sold_on_ebay()
        return answer

    early, outcome, [answer] = await _while_held(ebay, ebay_sync._sync_async(), _end())
    assert early == [True] and answer.json()["status"] == "ENDED"
    assert (outcome["sold"], outcome["after_end"]) == (0, 1)
    assert await _stored_sale(sessions) == (None, None, "ENDED")


@pytest.mark.parametrize("path", [LISTING, "1"])
async def test_an_order_is_reported_when_the_row_is_deleted_meanwhile(
    sessions, ebay, http, messages, tmp_path, path
):
    await _seed(sessions, tmp_path, status="ENDED")
    ebay.orders, ebay.hold = _sold_on_ebay(), ORDERS
    early, outcome, [answer] = await _while_held(ebay, ebay_sync._sync_async(), http.delete(path))
    assert early == [True] and answer.status_code == 200
    assert (outcome["sold"], outcome["after_end"]) == (0, 1)
    [message] = messages
    assert "inzwischen in der App gelöscht" in message


# ── Sendungsnummer ──────────────────────────────────────────────────


@pytest.mark.parametrize("second", ["route", "command"])
async def test_parallel_tracking_calls_send_once(sessions, ebay, http, tmp_path, second):
    await _seed(sessions, tmp_path, status="SOLD")
    [order] = ebay.orders = _sold_on_ebay()
    order["lineItems"][0]["lineItemId"] = "L1"
    body = {"tracking_number": "00340434161094042557", "carrier": "DHL"}
    command = SimpleNamespace(command="tracking", listing_id=1, confirm=True, order_id=None, **body)
    # Beim Melden selbst angehalten: Ein zweiter Aufruf ohne Sperre saehe noch keine Sendung.
    ebay.hold = f"POST {ORDERS}"
    _early, first, [other] = await _while_held(
        ebay,
        http.post(TRACKING, json=body),
        http.post(TRACKING, json=body) if second == "route" else ebay_setup._with_listing(command),
    )
    assert len(ebay.shipments) == 1
    assert first.json()["status"] == "uploaded"
    assert other.json()["status"] == "already_there" if second == "route" else "war schon gemeldet" in other


# ── Parallele Klicks auf einen Posten ───────────────────────────────


async def _six(http, path, body=None):
    answers = await asyncio.wait_for(asyncio.gather(*(http.post(path, json=body) for _ in range(6))), WAIT)
    return sorted(a.status_code for a in answers)


async def test_parallel_splits_keep_the_total(sessions, ebay, http, tmp_path):
    await _seed(sessions, tmp_path, quantity=5, status="DRAFT")
    assert await _six(http, "1/split", {"split_quantity": 1}) == [200, 200, 200, 200, 400, 400]
    assert [item.quantity for item in await _all(sessions, InventoryItem)] == [1] * 5


async def test_parallel_sales_count_once(sessions, ebay, http, tmp_path):
    await _seed(sessions, tmp_path, status="DRAFT")
    assert await _six(http, "1/sell", KLEINANZEIGEN) == [200] + [400] * 5
    assert len(await _all(sessions, DealFeedback)) == 1


async def test_parallel_uploads_keep_the_photo_limit(sessions, ebay, http, tmp_path):
    await _seed(sessions, tmp_path, status="DRAFT", photos=5)
    data = b64encode((tmp_path / "1" / "0.jpg").read_bytes()).decode()
    photo = {"filename": "neu.jpg", "content_type": "image/jpeg", "data_url": f"data:image/jpeg;base64,{data}"}
    assert await _six(http, "1/photos", {"photos": [photo]}) == [200, 200, 200, 400, 400, 400]
    assert [p.sort_order for p in await _all(sessions, InventoryPhoto)] == list(range(8))
    assert len(list((tmp_path / "1").iterdir())) == 8


async def test_parallel_valuation_starts_give_one_run(monkeypatch, sessions, http):
    sent = []
    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: sent.append(kwargs))
    # Verbindungen vorab oeffnen, sonst zieht der Aufbau die Aufrufe auseinander.
    await asyncio.gather(*(http.get("valuation/runs") for _ in range(6)))
    assert await _six(http, "valuation/run") == [200] + [409] * 5
    async with sessions() as session:
        assert (await session.execute(select(func.count(ValuationRun.id)))).scalar_one() == 1
    assert len(sent) == 1
