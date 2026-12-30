"""Versandvergleich (#52): Paketklassen, Empfehlung, Preistabelle, Schmerzgrenze."""

from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.routes import inventory as inventory_routes
from app.api.routes import listings as listings_routes
from app.api.routes import settings as settings_routes
from app.api.routes import shipping as shipping_routes
from app.domain.shipping import (
    Carrier,
    Channel,
    Delivery,
    Parcel,
    Tariff,
    check_table,
    compare,
    packed,
    parse_dimensions,
)
from app.models import Base, LegoSet, get_session
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import Listing, ListingStatus
from app.services import shipping as shipping_service
from app.services.dhl_label import Address, LabelError, LabelRequest, get_label_provider
from app.services.shipping_tariffs import DEFAULT_TARIFFS

TODAY = date(2026, 12, 25)
NEXT_YEAR = date(2027, 1, 1)
SMALL = Parcel(20, 14, 10, 1)  # Beispiel aus #38


def _short(tariffs):
    return [(t.carrier.value, t.name, t.price_eur) for t in tariffs]


# ── Regeln ──────────────────────────────────────────────────────────


def test_small_parcel_lists_classes_per_carrier_cheapest_first():
    result = compare(DEFAULT_TARIFFS, SMALL, TODAY)
    home = [t for t in result.options if t.delivery == Delivery.HOME]
    assert _short(home) == [
        ("DHL", "Päckchen S", 4.19),
        ("GLS", "XS", 4.59),
        ("DPD", "Classic XS", 5.15),
        ("HERMES", "Päckchen", 5.19),
        ("HERMES", "S-Paket", 5.79),
        ("DHL", "Paket 2 kg", 6.19),
    ]
    assert [t.price_eur for t in result.options] == sorted(t.price_eur for t in result.options)
    assert all(t.checked_on == TODAY and t.source_url.startswith("https://") for t in result.options)
    assert result.unavailable == {}


def test_recommendation_is_dhl_plus_two_cheapest_tracked():
    result = compare(DEFAULT_TARIFFS, SMALL, TODAY)
    # Das DHL-Päckchen ist billiger, hat 2026 aber weder Verfolgung noch Haftung.
    assert _short(result.recommended) == [
        ("GLS", "XS", 4.59), ("DPD", "Classic XS", 5.15), ("DHL", "Paket 2 kg", 6.19),
    ]
    assert result.cost == 4.59


def test_recommendation_needs_liability_for_the_value():
    tariffs = [t for t in DEFAULT_TARIFFS if t.carrier in (Carrier.HERMES, Carrier.DHL)]
    assert _short(compare(tariffs, SMALL, TODAY, 40).recommended)[0] == ("HERMES", "Päckchen", 5.19)
    assert _short(compare(tariffs, SMALL, TODAY, 60).recommended)[0] == ("HERMES", "S-Paket", 5.79)


def test_value_above_every_liability_warns_instead_of_dropping_everything():
    result = compare(DEFAULT_TARIFFS, SMALL, TODAY, 900)
    assert len(result.recommended) == 3
    assert result.liability_short is True
    assert compare(DEFAULT_TARIFFS, SMALL, TODAY, 700).liability_short is False  # GLS haftet bis 750 €
    assert compare(DEFAULT_TARIFFS, SMALL, TODAY).liability_short is False


def test_orientation_of_the_parcel_does_not_matter():
    turned = Parcel(10, 20, 14, 1)
    assert compare(DEFAULT_TARIFFS, turned, TODAY) == compare(DEFAULT_TARIFFS, SMALL, TODAY)


@pytest.mark.parametrize(
    ("parcel", "name"),
    [
        (Parcel(35, 25, 10, 2), "Päckchen S"),
        (Parcel(35.1, 25, 10, 2), "Päckchen M"),
        (Parcel(60, 30, 15, 2.01), "Paket 5 kg"),
        (Parcel(60, 31, 15, 1), "Paket 5 kg"),
        (Parcel(120, 60, 30, 5), "Paket 5 kg"),  # Gurtmaß genau 300 cm
    ],
)
def test_dhl_class_boundaries(parcel, name):
    dhl = [t for t in compare(DEFAULT_TARIFFS, parcel, TODAY).options if t.carrier == Carrier.DHL]
    assert dhl[0].name == name


def test_girth_limit_leaves_only_the_dhl_class_without_that_limit():
    dhl = [t for t in compare(DEFAULT_TARIFFS, Parcel(120, 60, 31, 5), TODAY).options if t.carrier == Carrier.DHL]
    assert [t.name for t in dhl] == ["Paket 31,5 kg"]


def test_sum_limit_survives_float_noise():
    hermes = [t for t in compare(DEFAULT_TARIFFS, Parcel(35.1, 5, 1.9, 1), TODAY).options if t.carrier == "HERMES"]
    assert hermes[0].name == "Päckchen"


def test_dhl_prices_switch_on_new_years_day():
    parcel = Parcel(40, 30, 15, 8)

    def dhl_price(day):
        return next(t.price_eur for t in compare(DEFAULT_TARIFFS, parcel, day).recommended if t.carrier == "DHL")

    assert dhl_price(date(2026, 12, 31)) == 10.49
    assert dhl_price(NEXT_YEAR) == 11.49


def test_2027_small_packet_is_tracked_but_covers_only_20_euro():
    flat = Parcel(30, 20, 4, 0.8)
    assert "Päckchen S" in [t.name for t in compare(DEFAULT_TARIFFS, flat, NEXT_YEAR, 15).recommended]
    assert "Päckchen S" not in [t.name for t in compare(DEFAULT_TARIFFS, flat, NEXT_YEAR, 80).recommended]


def test_carriers_without_a_class_come_with_a_reason():
    too_heavy = compare(DEFAULT_TARIFFS, Parcel(40, 30, 20, 45), TODAY)
    assert too_heavy.options == [] and too_heavy.recommended == [] and too_heavy.cost is None
    assert set(too_heavy.unavailable.values()) == {"Paket zu groß oder zu schwer"}

    before = compare(DEFAULT_TARIFFS, SMALL, date(2025, 8, 1))
    assert set(before.unavailable) == {Carrier.HERMES, Carrier.DPD, Carrier.GLS}
    assert before.unavailable[Carrier.GLS] == "kein gültiger Tarif am 01.08.2025"


# ── Kleinanzeigen-Versand (#38) ─────────────────────────────────────

KA_DAY = date(2026, 12, 30)  # Abruftag der Kleinanzeigen-Hilfe


def _ka(tariffs):
    return [(t.carrier.value, t.name, t.delivery.value, t.price_eur) for t in tariffs]


def test_kleinanzeigen_classes_for_the_small_parcel():
    result = compare(DEFAULT_TARIFFS, SMALL, KA_DAY)
    # Groessere Klassen desselben Wegs bieten nichts zusaetzlich und fallen weg.
    assert _ka(result.kleinanzeigen) == [
        ("HERMES", "Päckchen", "SHOP", 3.70),
        ("HERMES", "S-Paket", "SHOP", 4.50),
        ("HERMES", "Päckchen", "HOME", 4.89),
        ("HERMES", "S-Paket", "HOME", 5.49),
        ("DHL", "Paket S", "HOME", 6.19),
    ]
    assert all(t.channel == Channel.KLEINANZEIGEN and t.checked_on == KA_DAY for t in result.kleinanzeigen)


def test_kleinanzeigen_stays_out_of_options_recommendation_and_cost():
    # Bei „Sicher bezahlen“ zahlt der Kaeufer: die Marge rechnet weiter mit dem Direktversand.
    direct = [t for t in DEFAULT_TARIFFS if t.channel == Channel.DIRECT]
    with_ka, without = compare(DEFAULT_TARIFFS, SMALL, KA_DAY), compare(direct, SMALL, KA_DAY)
    assert with_ka.options == without.options and with_ka.recommended == without.recommended
    assert with_ka.cost == without.cost == 4.59
    assert all(t.channel == Channel.DIRECT for t in with_ka.options)
    assert without.kleinanzeigen == []


def test_kleinanzeigen_pick_needs_liability_for_the_value():
    def pick(value):
        tariff = compare(DEFAULT_TARIFFS, SMALL, KA_DAY, value).kleinanzeigen_pick
        return (tariff.name, tariff.delivery.value, tariff.price_eur)

    assert pick(None) == ("Päckchen", "SHOP", 3.70)
    assert pick(40) == ("Päckchen", "SHOP", 3.70)
    # 300-€-Set: Das Päckchen haftet nur bis 50 €, das S-Paket bis 500 €.
    assert pick(300) == ("S-Paket", "SHOP", 4.50)
    assert pick(5000) == ("S-Paket", "SHOP", 4.50)  # gefordert werden hoechstens 500 €


def test_kleinanzeigen_starts_on_the_day_it_was_read():
    assert compare(DEFAULT_TARIFFS, SMALL, TODAY).kleinanzeigen == []


def test_kleinanzeigen_dhl_has_no_paeckchen_and_stops_at_31_5_kg():
    flat = compare(DEFAULT_TARIFFS, Parcel(30, 20, 4, 0.8), KA_DAY).kleinanzeigen
    assert ("DHL", "Paket S", "HOME", 6.19) in _ka(flat)
    assert all("Päckchen" not in t.name for t in flat if t.carrier == Carrier.DHL)
    assert compare(DEFAULT_TARIFFS, Parcel(40, 30, 20, 32), KA_DAY).kleinanzeigen == []


def test_same_class_in_both_channels_is_no_overlap():
    check_table(list(DEFAULT_TARIFFS))  # Hermes Päckchen gibt es direkt und ueber Kleinanzeigen
    ka = next(t for t in DEFAULT_TARIFFS if t.channel == Channel.KLEINANZEIGEN)
    with pytest.raises(ValueError, match="gleichzeitig"):
        check_table([ka, ka.model_copy(update={"price_eur": 9.99})])


def test_saved_tables_without_channel_stay_direct():
    row = DEFAULT_TARIFFS[0].model_dump(mode="json")
    del row["channel"]
    assert Tariff.model_validate(row).channel == Channel.DIRECT


def test_packed_adds_carton_and_padding():
    assert packed(Parcel(47.5, 37.5, 9, 1.845)) == Parcel(51.5, 41.5, 13, 2.245)


def test_parse_dimensions():
    assert parse_dimensions("48 x 37,5 x 9 cm") == (48, 37.5, 9)
    assert parse_dimensions("48×37×9") == (48, 37, 9)
    for bad in (None, "", "48 x 37 cm", "0 x 37 x 9 cm", "groß"):
        assert parse_dimensions(bad) is None


async def test_label_adapter_is_a_mock_with_payment_step():
    provider = get_label_provider()
    assert provider.is_mock is True
    address = Address("Erika Mustermann", "Musterweg", "1", "12345", "Musterstadt")
    order = await provider.create_order(LabelRequest("LA-1", "Paket 2 kg", SMALL, address, address))
    assert order.paid is False and order.checkout_url
    with pytest.raises(LabelError, match="nicht bezahlt"):
        await provider.get_label(order.order_id)
    provider.pay(order.order_id)
    assert (await provider.get_label(order.order_id)).startswith(b"%PDF")
    with pytest.raises(LabelError, match="gibt es nicht"):
        await provider.get_label("MOCK-unbekannt")


# ── API ─────────────────────────────────────────────────────────────


@pytest.fixture
async def sessions():
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def client(sessions, monkeypatch):
    monkeypatch.setattr(shipping_service, "today", lambda: TODAY)
    monkeypatch.setattr(shipping_routes, "today", lambda: TODAY)

    async def _session():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(shipping_routes.router, prefix="/shipping")
    app.include_router(inventory_routes.router, prefix="/inventory")
    app.include_router(listings_routes.router, prefix="/inventory")
    app.include_router(settings_routes.router, prefix="/settings")
    app.dependency_overrides[get_session] = _session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def _item(sessions, *, listing=False, **fields) -> int:
    values = {
        "item_type": "LEGO", "set_number": "10000", "set_name": "Testset", "quantity": 1,
        "location_box": "B01", **fields,
    }
    async with sessions() as session:
        item = InventoryItem(
            buy_price=50.0, buy_date=date(2026, 1, 10), status=InventoryStatus.HOLDING.value, **values
        )
        if listing:
            item.listings.append(
                Listing(platform="KLEINANZEIGEN", status=ListingStatus.DRAFT.value, price_type="VB",
                        title="LEGO", body="Text", current_price=100.0)
            )
        session.add(item)
        await session.commit()
        return item.id


PARCEL = {"length_cm": 20, "width_cm": 14, "height_cm": 10, "weight_kg": 1}


async def test_compare_endpoint(client):
    response = await client.get("/shipping/compare", params=PARCEL)
    assert response.status_code == 200
    body = response.json()
    assert body["day"] == "2026-12-25"
    assert [row["carrier"] for row in body["recommended"]] == ["GLS", "DPD", "DHL"]
    assert body["options"][0]["checked_on"] == "2026-12-25"
    assert body["kleinanzeigen"] == []  # Kleinanzeigen-Tarife gelten erst ab 30.12.2026
    assert body["kleinanzeigen_pick"] is None


@pytest.mark.parametrize("bad", [{"length_cm": 0}, {"weight_kg": -1}, {"height_cm": "nan"}, {"width_cm": 9999}])
async def test_compare_rejects_nonsense(client, bad):
    assert (await client.get("/shipping/compare", params={**PARCEL, **bad})).status_code == 422


async def test_examples_cover_three_sets(client):
    examples = (await client.get("/shipping/examples")).json()
    costs = {
        e["set_number"]: [(t["carrier"], t["price_eur"]) for t in e["comparison"]["recommended"]] for e in examples
    }
    assert costs == {
        "75251": [("GLS", 6.89), ("DPD", 6.95), ("DHL", 7.69)],
        "42055": [("DHL", 10.49), ("DPD", 10.95), ("GLS", 10.99)],
        "75192": [("HERMES", 10.99), ("DPD", 18.69), ("DHL", 18.99)],
    }
    assert all(e["source_url"].startswith("https://") for e in examples)


async def test_tariffs_are_editable_without_deploy(client):
    table = (await client.get("/shipping/tariffs")).json()
    assert table["customized"] is False

    rows = table["tariffs"]
    gls = next(r for r in rows if r["carrier"] == "GLS" and r["name"] == "XS" and r["delivery"] == "HOME")
    gls["price_eur"] = 9.99
    saved = await client.put("/shipping/tariffs", json={"tariffs": rows})
    assert saved.status_code == 200 and saved.json()["customized"] is True

    recommended = (await client.get("/shipping/compare", params=PARCEL)).json()["recommended"]
    assert [row["carrier"] for row in recommended] == ["DPD", "HERMES", "DHL"]
    # Der JSON-Blob gehoert nicht in die allgemeine Einstellungsliste.
    assert "shipping_tariffs" not in [s["key"] for s in (await client.get("/settings/")).json()]

    reset = (await client.delete("/shipping/tariffs")).json()
    assert reset["customized"] is False
    assert (await client.get("/shipping/compare", params=PARCEL)).json()["recommended"][0]["carrier"] == "GLS"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"valid_to": "2020-01-01"}, "Gültig bis"),
        ({"source_url": "javascript:alert(1)"}, "http"),
        ({"source_url": "  "}, "leer"),
        ({"name": " "}, "leer"),
        ({"price_eur": 0}, "greater than 0"),
        ({"carrier": "UPS"}, "DHL"),
        ({"max_length_cm": None, "max_girth_cm": None, "max_longest_plus_shortest_cm": None}, "Maßgrenze"),
    ],
)
async def test_tariff_rows_are_validated(client, change, message):
    row = (await client.get("/shipping/tariffs")).json()["tariffs"][0]
    response = await client.put("/shipping/tariffs", json={"tariffs": [{**row, **change}]})
    assert response.status_code == 422
    assert message in response.text


async def test_overlapping_and_empty_tables_are_rejected(client):
    row = (await client.get("/shipping/tariffs")).json()["tariffs"][0]
    twice = await client.put("/shipping/tariffs", json={"tariffs": [row, {**row, "valid_from": "2026-06-01"}]})
    assert twice.status_code == 422 and "gelten gleichzeitig" in twice.text
    assert (await client.put("/shipping/tariffs", json={"tariffs": []})).status_code == 422
    assert (await client.get("/shipping/tariffs")).json()["customized"] is False


async def test_unreadable_table_falls_back_to_the_default(client, sessions):
    from app.models.settings import AppSetting

    async with sessions() as session:
        session.add(AppSetting(key="shipping_tariffs", value='[{"carrier": "UPS"}]', category="internal"))
        await session.commit()
    table = (await client.get("/shipping/tariffs")).json()
    assert table["customized"] is False and len(table["tariffs"]) == len(DEFAULT_TARIFFS)


async def test_item_without_known_size_asks_for_it(client, sessions):
    item_id = await _item(sessions)
    assert (await client.get(f"/shipping/items/{item_id}")).json() == {
        "source": None, "source_url": None, "comparison": None,
        "min_price": {"KLEINANZEIGEN": 61.99, "EBAY": 61.99},  # mit Versandpauschale 6,99 €
    }
    assert (await client.get("/shipping/items/999")).status_code == 404


async def test_manual_size_wins_over_catalog_and_can_be_cleared(client, sessions):
    item_id = await _item(sessions, set_number="75251")
    catalog = (await client.get(f"/shipping/items/{item_id}")).json()
    assert catalog["source"] == "CATALOG" and "bricklink" in catalog["source_url"]
    assert catalog["comparison"]["parcel"] == {"length_cm": 51.5, "width_cm": 41.5, "height_cm": 13, "weight_kg": 2.245}

    manual = (await client.put(f"/shipping/items/{item_id}/parcel", json=PARCEL)).json()
    assert manual["source"] == "MANUAL" and manual["comparison"]["parcel"] == PARCEL

    empty = dict.fromkeys(PARCEL)
    assert (await client.put(f"/shipping/items/{item_id}/parcel", json=empty)).json()["source"] == "CATALOG"


@pytest.mark.parametrize("change", [{"weight_kg": None}, {"length_cm": 0}, {"width_cm": 301}])
async def test_incomplete_or_absurd_sizes_are_rejected(client, sessions, change):
    item_id = await _item(sessions)
    assert (await client.put(f"/shipping/items/{item_id}/parcel", json={**PARCEL, **change})).status_code == 422


async def test_size_from_lego_sets_table(client, sessions):
    async with sessions() as session:
        session.add(LegoSet(set_number="10000", set_name="Testset", theme="City", release_year=2024,
                            weight_kg=1.0, box_dimensions="30 x 20 x 6 cm"))
        await session.commit()
    body = (await client.get(f"/shipping/items/{await _item(sessions)}")).json()
    assert body["source"] == "CATALOG"
    assert body["comparison"]["parcel"] == {"length_cm": 34, "width_cm": 24, "height_cm": 10, "weight_kg": 1.4}


async def test_split_keeps_the_size(client, sessions):
    item_id = await _item(sessions, quantity=3)
    await client.put(f"/shipping/items/{item_id}/parcel", json=PARCEL)
    new = (await client.post(f"/inventory/{item_id}/split", json={"split_quantity": 1})).json()
    assert (await client.get(f"/shipping/items/{new['id']}")).json()["source"] == "MANUAL"


# ── Schmerzgrenze ───────────────────────────────────────────────────

KA_URL = "https://www.kleinanzeigen.de/s-anzeige/x/1"


async def _activate(client, sessions, item_id, **body):
    async with sessions() as session:
        listing_id = (await session.execute(select(Listing.id).where(Listing.item_id == item_id))).scalar_one()
    response = await client.post(f"/inventory/{item_id}/listings/{listing_id}/activate", json={"url": KA_URL, **body})
    assert response.status_code == 200, response.text
    return response.json()["min_price"]


async def test_activation_adds_shipping_to_the_floor(client, sessions):
    item_id = await _item(sessions, listing=True)
    await client.put(f"/shipping/items/{item_id}/parcel", json=PARCEL)
    assert await _activate(client, sessions, item_id) == 59.59  # 50 € + 10 % + GLS XS 4,59 €


async def test_activation_without_size_uses_the_flat_rate(client, sessions):
    assert await _activate(client, sessions, await _item(sessions, listing=True)) == 61.99


async def test_own_floor_beats_the_default(client, sessions):
    item_id = await _item(sessions, listing=True, set_number="75251")
    assert await _activate(client, sessions, item_id, min_price=55) == 55


async def test_manual_listing_adds_shipping_to_the_floor(client, sessions):
    item_id = await _item(sessions)
    await client.put(f"/shipping/items/{item_id}/parcel", json=PARCEL)
    response = await client.post(
        f"/inventory/{item_id}/listings", json={"platform": "KLEINANZEIGEN", "current_price": 100}
    )
    assert response.json()["min_price"] == 59.59
