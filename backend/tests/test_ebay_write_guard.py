"""eBay-Schreibsperre und Sendungsnummer (#49).

Ein Schreibzugriff geht nur raus, wenn EBAY_DRY_RUN aus ist UND die Aktion
bestaetigt wurde; die Umgebung (sandbox/production) aendert daran nichts.
"""

import json
import socket
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from types import SimpleNamespace

import httpx
import pytest
import structlog
from fastapi import HTTPException

from app.api.routes import listings as listing_routes
from app.config import Settings, settings
from app.models.listing import Listing, ListingPriceChange, ListingStatus
from app.services import ebay_api, ebay_tracking
from app.services import shipping as shipping_service
from app.services.ebay_api import EbayClient, EbayConfig, EbayConfirmationError, EbayDryRunError
from app.services.sales_mode import SalesMode
from app.tasks import ebay_sync
from app.tools import ebay_setup
from tests.test_ebay_listing import CONFIG, FakeEbay, _draft, _fresh_token_cache, _published, db, photo_root

__all__ = ["_fresh_token_cache", "db", "photo_root"]  # Fixtures

ORDER = "12-34567-89012"
NUMBER = "00340434161094042557"
TRACKING = listing_routes.EbayTrackingRequest(tracking_number=NUMBER, carrier="DHL")


class FakeEbayWithShipping(FakeEbay):
    """Dazu die Fulfillment-Aufrufe zu einer einzelnen Bestellung, Felder laut Spec."""

    def __init__(self):
        super().__init__()
        self.shipments: dict[str, list[dict]] = {}
        self.timeout_after_shipping = False  # eBay fuehrt aus, die Antwort geht verloren

    def handler(self, request):
        parts = request.url.path.split("/")
        if not request.url.path.startswith("/sell/fulfillment/v1/order/"):
            return super().handler(request)
        self.calls.append(request)
        order_id = parts[5]
        if len(parts) == 6:
            found = [o for o in self.orders if o["orderId"] == order_id]
            return httpx.Response(200, json=found[0]) if found else httpx.Response(404, json={"errors": []})
        shipments = self.shipments.setdefault(order_id, [])
        if request.method == "GET":
            return httpx.Response(200, json={"fulfillments": shipments, "total": len(shipments)})
        body = json.loads(request.content)
        # Im Aufruf trackingNumber, in der Antwort shipmentTrackingNumber.
        shipments.append({"shipmentTrackingNumber": body["trackingNumber"], "lineItems": body["lineItems"]})
        if self.timeout_after_shipping:
            raise httpx.ReadTimeout("timeout", request=request)
        return httpx.Response(201, headers={"Location": f"{request.url}/{body['trackingNumber']}"})

    def writes(self) -> list[str]:
        return [r.url.path for r in self.calls if r.method != "GET" and "oauth2" not in r.url.path]


@pytest.fixture
def fake():
    return FakeEbayWithShipping()


def _order(sku, *, order_id=ORDER, cancelled=False, line="L1", qty=1):
    return {
        "orderId": order_id,
        "cancelStatus": {"cancelState": "CANCELED" if cancelled else "NONE_REQUESTED"},
        "lineItems": [{"sku": sku, "lineItemId": line, "quantity": qty}, {"sku": "FREMD", "lineItemId": "L9"}],
    }


def _use(monkeypatch, fake, **config):
    """Die Routen gegen den simulierten Server, mit dieser Konfiguration."""
    monkeypatch.setattr(
        listing_routes,
        "ebay_client",
        lambda confirmed: EbayClient(
            replace(CONFIG, **config), confirmed=confirmed, transport=httpx.MockTransport(fake.handler)
        ),
    )


async def _no_telegram(_text):
    return False


async def _publish(item, listing, db, confirm):
    return await listing_routes.publish_on_ebay(item.id, listing.id, confirm_ebay=confirm, session=db)


async def _change_price(item, listing, db, confirm):
    data = listing_routes.ListingUpdate(current_price=600.0)
    return await listing_routes.update_listing(item.id, listing.id, data, confirm_ebay=confirm, session=db)


async def _accept(item, listing, db, confirm):
    return await listing_routes.accept_suggestion(item.id, listing.id, confirm_ebay=confirm, session=db)


async def _end(item, listing, db, confirm):
    return await listing_routes.end_listing(item.id, listing.id, confirm_ebay=confirm, session=db)


async def _track(item, listing, db, confirm):
    return await listing_routes.send_tracking_to_ebay(item.id, listing.id, TRACKING, confirm_ebay=confirm, session=db)


ACTIONS = [_publish, _change_price, _accept, _end, _track]


async def _listing_for(action, db, fake, photo_root):
    """Fuers Einstellen ein Entwurf, sonst ein laufendes Angebot mit Preisvorschlag."""
    if action is _publish:
        listing, item = _draft(db, photo_root)
    else:
        listing, item = await _published(db, fake, photo_root)
        listing.suggested_price = 585.0
        item.buy_price = 100.0  # Vorschlag liegt über den Kosten
        fake.orders = [_order(listing.ebay_sku)]
    db._session.commit()
    return listing, item


def _stored(db, listing) -> dict:
    db._session.expire_all()
    row = db._session.get(Listing, listing.id)
    return {column.key: getattr(row, column.key) for column in Listing.__table__.columns}


# ── Testmodus ────────────────────────────────────────────────────────


def test_dry_run_is_the_default_everywhere():
    assert Settings.model_fields["ebay_dry_run"].default is True
    assert EbayConfig("production", "id", "secret", None, "token", "EBAY_DE").dry_run is True


@pytest.fixture
def network(monkeypatch):
    """Echter HTTP-Client, aber jeder Verbindungsversuch wird notiert und scheitert."""
    attempts: list[str] = []

    def _refuse(host, *_args, **_kwargs):
        attempts.append(host.decode() if isinstance(host, bytes) else str(host))
        raise socket.gaierror("Netz ist im Test gesperrt")

    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    monkeypatch.setattr(socket.socket, "connect", lambda _self, address: _refuse(address))
    for name in ("client_id", "client_secret", "refresh_token"):
        monkeypatch.setattr(settings, f"ebay_{name}", f"test-{name}")
    return attempts


@pytest.mark.parametrize("environment", ["sandbox", "production"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_dry_run_makes_no_network_call(monkeypatch, db, fake, photo_root, network, action, environment):
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", photo_root)
    monkeypatch.setattr(settings, "ebay_environment", environment)
    monkeypatch.setattr(settings, "ebay_dry_run", True)
    listing, item = await _listing_for(action, db, fake, photo_root)
    before = _stored(db, listing)

    with structlog.testing.capture_logs() as logs:
        try:
            await action(item, listing, db, True)  # auch bestaetigt geht nichts raus
        except HTTPException as exc:
            assert exc.status_code == 409
            assert "nichts an eBay geschickt" in exc.detail
    db._session.commit()

    assert network == []
    [entry] = [x for x in logs if x["event"] == "ebay.dry_run"]
    assert entry["payload"] and entry["environment"] == environment
    assert _stored(db, listing) == before


@pytest.mark.parametrize("action", ACTIONS)
async def test_the_network_probe_sees_calls_once_dry_run_is_off(
    monkeypatch, db, fake, photo_root, network, action
):
    """Gegenprobe: ohne Testmodus schlaegt die Sperre im vorigen Test wirklich an."""
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", photo_root)
    monkeypatch.setattr(settings, "ebay_dry_run", False)
    listing, item = await _listing_for(action, db, fake, photo_root)
    with pytest.raises(HTTPException) as exc:
        await action(item, listing, db, True)
    assert exc.value.status_code == 502
    assert "api.sandbox.ebay.com" in network


async def test_dry_run_publish_returns_the_complete_payload(monkeypatch, db, fake, photo_root):
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", photo_root)
    _use(monkeypatch, fake, dry_run=True)
    listing, item = _draft(db, photo_root)

    response = await _publish(item, listing, db, False)

    assert (response.status, response.ebay_listing_id) == (ListingStatus.DRAFT.value, None)
    payload = response.dry_run_payload
    assert payload["offer"]["sku"] == payload["sku"] and "-S-" in payload["sku"]
    assert payload["offer"]["pricingSummary"]["price"] == {"value": "649.90", "currency": "EUR"}
    assert payload["inventory_item"]["product"]["imageUrls"] == ["<Foto 01.jpg>", "<Foto 02.jpg>"]
    assert fake.calls == []


# ── Bestaetigung ─────────────────────────────────────────────────────


@pytest.mark.parametrize("environment", ["sandbox", "production"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_without_confirmation_nothing_is_sent(monkeypatch, db, fake, photo_root, action, environment):
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", photo_root)
    _use(monkeypatch, fake, environment=environment)
    listing, item = await _listing_for(action, db, fake, photo_root)
    before = _stored(db, listing)

    with pytest.raises(HTTPException) as exc:
        await action(item, listing, db, False)
    db._session.rollback()

    assert exc.value.status_code == 409
    assert "Bestätigung" in exc.value.detail
    assert fake.calls == []
    assert _stored(db, listing) == before


@pytest.mark.parametrize("action", ACTIONS)
async def test_confirmed_and_switched_on_it_goes_out(monkeypatch, db, fake, photo_root, action):
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", photo_root)
    _use(monkeypatch, fake)
    monkeypatch.setattr(ebay_sync, "_notify", _no_telegram)
    listing, item = await _listing_for(action, db, fake, photo_root)
    await action(item, listing, db, True)
    assert fake.writes()


async def _publish_command(monkeypatch, fake, db, listing):
    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr("app.models.base.async_session", _session)
    monkeypatch.setattr(EbayConfig, "from_settings", lambda: CONFIG)
    transport = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(ebay_setup, "EbayClient", partial(EbayClient, transport=transport))
    await ebay_setup._with_listing(SimpleNamespace(command="publish", listing_id=listing.id, confirm=True))


@pytest.mark.parametrize("via", ["route", "command"])
async def test_confirmed_publish_adds_shipping_to_the_floor(monkeypatch, db, fake, photo_root, via):
    """Versandpreis (#52) kommt auch ueber den bestaetigten Weg in der Schmerzgrenze an."""
    monkeypatch.setattr(listing_routes, "PHOTO_STORAGE_ROOT", photo_root)
    monkeypatch.setattr(shipping_service, "today", lambda: date(2026, 12, 25))
    listing, item = _draft(db, photo_root)
    listing.current_price = 100.0
    item.buy_price = 50.0
    item.package_length_cm, item.package_width_cm, item.package_height_cm = 20, 14, 10
    item.package_weight_kg = 1
    db._session.commit()

    if via == "route":
        _use(monkeypatch, fake)
        await _publish(item, listing, db, True)
    else:
        await _publish_command(monkeypatch, fake, db, listing)

    stored = _stored(db, listing)
    # 55 € + GLS XS 4,59 €, privat ohne eBay-Gebühr
    assert (stored["status"], stored["min_price"]) == (ListingStatus.ACTIVE.value, 59.59)


WRITES = {
    "put_inventory_item": ("SKU", {}),
    "create_offer": ({},),
    "update_offer": ("O1", {}),
    "publish_offer": ("O1",),
    "withdraw_offer": ("O1",),
    "create_location": ("lager", {}),
    "opt_in_business_policies": (),
    "create_policy": ("return", {}),
    "upload_image": (b"jpg", "01.jpg"),
    "create_shipping_fulfillment": (ORDER, {}),
}


@pytest.mark.parametrize("method", WRITES)
@pytest.mark.parametrize(
    ("dry_run", "confirmed", "expected"),
    [(True, False, EbayDryRunError), (True, True, EbayDryRunError), (False, False, EbayConfirmationError)],
)
async def test_every_writing_client_method_is_guarded(fake, method, dry_run, confirmed, expected):
    config = replace(CONFIG, environment="production", dry_run=dry_run)
    async with EbayClient(config, confirmed=confirmed, transport=httpx.MockTransport(fake.handler)) as client:
        with pytest.raises(expected):
            await getattr(client, method)(*WRITES[method])
    assert fake.calls == []


async def test_every_real_call_is_logged(fake):
    async with EbayClient(CONFIG, confirmed=True, transport=httpx.MockTransport(fake.handler)) as client:
        with structlog.testing.capture_logs() as logs:
            await client.withdraw_offer("O1")
    [entry] = [x for x in logs if x["event"] == "ebay.call"]
    assert (entry["method"], entry["path"], entry["status"]) == ("POST", "/sell/inventory/v1/offer/O1/withdraw", 200)


# ── Tageslimit ───────────────────────────────────────────────────────


@pytest.mark.parametrize(("age", "allowed"), [(timedelta(hours=1), False), (timedelta(hours=25), True)])
async def test_at_most_250_price_changes_per_offer_and_day(monkeypatch, db, fake, photo_root, age, allowed):
    _use(monkeypatch, fake)
    listing, item = await _published(db, fake, photo_root)
    changed_at = datetime.now(UTC) - age
    for _ in range(250):
        db.add(ListingPriceChange(listing_id=listing.id, changed_at=changed_at, old_price=1.0, new_price=2.0))
    db._session.commit()
    db._session.expire_all()

    if allowed:
        assert (await _change_price(item, listing, db, True)).current_price == 600.0
        return
    with pytest.raises(HTTPException) as exc:
        await _change_price(item, listing, db, True)
    assert exc.value.status_code == 429
    assert fake.calls == []


# ── Sendungsnummer ───────────────────────────────────────────────────


@pytest.fixture
async def sold(monkeypatch, db, fake, photo_root):
    _use(monkeypatch, fake)
    listing, item = await _published(db, fake, photo_root)
    listing.status = ListingStatus.SOLD.value
    db._session.commit()
    fake.orders = [_order(listing.ebay_sku, qty=2)]
    return item, listing


def _request(number=NUMBER, carrier="DHL", order_id=None):
    return listing_routes.EbayTrackingRequest(tracking_number=number, carrier=carrier, order_id=order_id)


async def _send(sold, db, **kwargs):
    item, listing = sold
    return await listing_routes.send_tracking_to_ebay(
        item.id, listing.id, _request(**kwargs), confirm_ebay=True, session=db
    )


async def test_tracking_number_is_sent_with_the_own_line_items(db, fake, sold):
    response = await _send(sold, db, number=" 0034 0434-1610 9404 2557 ")

    assert (response.status, response.order_id, response.tracking_number) == ("uploaded", ORDER, NUMBER)
    assert fake.writes() == [f"/sell/fulfillment/v1/order/{ORDER}/shipping_fulfillment"]
    assert json.loads(fake.calls[-1].content) == {
        "shippingCarrierCode": "DHL",
        "trackingNumber": NUMBER,
        "lineItems": [{"lineItemId": "L1", "quantity": 2}],
    }


async def test_sending_the_same_number_again_does_nothing(db, fake, sold):
    await _send(sold, db)
    assert (await _send(sold, db)).status == "already_there"
    assert len(fake.writes()) == 1


async def test_retry_after_a_timeout_does_not_send_twice(db, fake, sold):
    fake.timeout_after_shipping = True
    with pytest.raises(HTTPException) as exc:
        await _send(sold, db)
    assert exc.value.status_code == 502
    assert (await _send(sold, db)).status == "already_there"
    assert len(fake.writes()) == 1


async def test_a_different_number_on_the_order_is_not_overwritten(db, fake, sold):
    await _send(sold, db)
    with pytest.raises(HTTPException) as exc:
        await _send(sold, db, number="ANDERE123")
    assert exc.value.status_code == 400
    assert NUMBER in exc.value.detail
    assert len(fake.writes()) == 1


async def test_shipment_of_another_article_in_the_same_order_does_not_count(db, fake, sold):
    fake.shipments[ORDER] = [{"shipmentTrackingNumber": "FREMD1", "lineItems": [{"lineItemId": "L9", "quantity": 1}]}]
    assert (await _send(sold, db)).status == "uploaded"


async def test_several_orders_need_the_order_number(db, fake, sold):
    _item, listing = sold
    fake.orders.append(_order(listing.ebay_sku, order_id="99-00000-00001"))
    fake.orders.append(_order(listing.ebay_sku, order_id="99-00000-00002", cancelled=True))
    with pytest.raises(HTTPException) as exc:
        await _send(sold, db)
    assert exc.value.status_code == 400
    assert exc.value.detail.endswith(f"{ORDER}, 99-00000-00001")  # die stornierte fehlt

    assert (await _send(sold, db, order_id="99-00000-00001")).order_id == "99-00000-00001"
    assert list(fake.shipments) == ["99-00000-00001"]


@pytest.mark.parametrize(
    ("orders", "order_id", "message"),
    [
        ([], None, "Keine eBay-Bestellung"),
        ([], "00-1", "gehört nicht zu diesem"),
        ([_order("ANDERE-SKU", order_id="00-1")], "00-1", "gehört nicht zu diesem"),
        ([_order("EIGENE-SKU", order_id="00-1", cancelled=True)], "00-1", "storniert"),
    ],
)
async def test_unusable_orders_are_refused(db, fake, sold, orders, order_id, message):
    sold[1].ebay_sku = "EIGENE-SKU"
    fake.orders = orders
    with pytest.raises(HTTPException) as exc:
        await _send(sold, db, order_id=order_id)
    assert exc.value.status_code == 400
    assert message in exc.value.detail
    assert fake.writes() == []


@pytest.mark.parametrize("number", ["ABC_123", "Ünicode1", "   "])
def test_tracking_number_takes_only_letters_and_digits(number):
    with pytest.raises(ebay_api.EbayInputError):
        ebay_tracking.clean_tracking_number(number)


@pytest.mark.parametrize("status", [ListingStatus.DRAFT.value, ListingStatus.ACTIVE.value])
async def test_listing_without_api_offer_has_no_tracking(monkeypatch, db, fake, photo_root, status):
    _use(monkeypatch, fake)
    listing, item = _draft(db, photo_root)
    listing.status = status  # ACTIVE ohne Angebots-ID: von Hand eingestellt
    db._session.commit()
    with pytest.raises(HTTPException) as exc:
        await _send((item, listing), db)
    assert exc.value.status_code == 400
    assert fake.calls == []


# ── Befehle und Status ───────────────────────────────────────────────


@pytest.mark.parametrize("dry_run", [True, False])
async def test_status_tells_the_app_about_the_switch(monkeypatch, dry_run):
    monkeypatch.setattr(settings, "ebay_dry_run", dry_run)
    assert (await listing_routes.ebay_status()).dry_run is dry_run


@pytest.fixture
def private_mode(monkeypatch):
    """`setup` liest den Verkaufsmodus aus der Datenbank; hier ohne Datenbank."""

    async def _mode():
        return SalesMode.PRIVATE

    monkeypatch.setattr(ebay_setup, "_sales_mode", _mode)


def test_setup_command_shows_the_data_in_dry_run(monkeypatch, capsys, network, private_mode):
    monkeypatch.setattr(settings, "ebay_dry_run", True)
    monkeypatch.setattr(settings, "ebay_location_postal_code", "10115")
    monkeypatch.setattr(settings, "ebay_location_city", "Berlin")
    assert ebay_setup.main(["setup", "--confirm"]) == 0
    text = capsys.readouterr().out
    assert "nichts an eBay geschickt" in text
    assert '"DE_DHLPaket"' in text and '"10115"' in text
    assert network == []


def test_setup_command_needs_confirm_once_dry_run_is_off(monkeypatch, capsys, network, private_mode):
    monkeypatch.setattr(settings, "ebay_dry_run", False)
    assert ebay_setup.main(["setup"]) == 1
    assert "braucht deine Bestätigung" in capsys.readouterr().err
    assert network == []


async def test_tracking_command_reports_the_number(monkeypatch, capsys, db, fake, sold):
    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr("app.models.base.async_session", _session)
    monkeypatch.setattr(EbayConfig, "from_settings", lambda: CONFIG)
    monkeypatch.setattr(
        ebay_setup, "EbayClient", partial(EbayClient, transport=httpx.MockTransport(fake.handler))
    )
    command = ["tracking", str(sold[1].id), NUMBER, "--carrier", "DHL"]

    with pytest.raises(EbayConfirmationError):
        await ebay_setup._run(ebay_setup._parser().parse_args(command))
    assert fake.calls == []

    assert await ebay_setup._run(ebay_setup._parser().parse_args([*command, "--confirm"])) == 0
    assert f"Sendungsnummer {NUMBER} zu Bestellung {ORDER} gemeldet" in capsys.readouterr().out
