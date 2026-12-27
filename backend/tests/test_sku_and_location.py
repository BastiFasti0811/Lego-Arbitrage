"""SKU, Lagerort und Pickzeile (#47): ohne Standort und SKU kein Listing."""

import importlib.util
import json
import logging
from datetime import date
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.api.routes import inventory
from app.api.routes.inventory import (
    InventoryAdd,
    InventoryUpdate,
    SellRequest,
    SplitRequest,
    add_inventory_item,
    mark_as_sold,
    split_inventory_item,
    update_inventory_item,
)
from app.api.routes.listings import (
    ListingActivateRequest,
    ListingCreate,
    ListingPrepareRequest,
    ListingUpdate,
    activate_listing,
    create_listing,
    prepare_listing,
    update_listing,
)
from app.api.routes.picks import list_picks, ship_item
from app.domain.stock_location import location_label, normalize_box, parse_free_text, sku_for
from app.models import Base, get_session
from app.models.inventory import InventoryItem
from app.models.listing import Listing, ListingStatus
from app.services.ebay_api import EbayInputError
from app.services.ebay_listing import check_publishable
from app.services.picking import pick_text
from app.tools import import_inventory

MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "d9b3e6a1f572_sku_und_lagerort.py"


class _AsyncSessionAdapter:
    def __init__(self, sync_session):
        self.sync = sync_session

    async def execute(self, statement):
        return self.sync.execute(statement)

    def add(self, obj):
        self.sync.add(obj)

    async def flush(self):
        self.sync.flush()

    async def commit(self):
        self.sync.commit()

    async def rollback(self):
        self.sync.rollback()

    async def refresh(self, obj):
        self.sync.refresh(obj)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield _AsyncSessionAdapter(session)
    engine.dispose()


async def _add(db, **overrides):
    data = {
        "item_type": "GENERIC", "set_name": "Radio", "buy_date": date(2026, 1, 10), "location_box": "B03",
        "location_slot": "2", **overrides,
    }
    return await add_inventory_item(InventoryAdd(**data), db)


def _row(db, item_id) -> InventoryItem:
    return db.sync.get(InventoryItem, item_id)


# ── Regeln ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("3", "B03"), ("b3", "B03"), ("Kiste 12", "B12"), ("B-007", "B07"), ("B120", "B120"), (" regal  a ", "REGAL A"),
     ("", None), ("  ", None), (None, None)],
)
def test_box_spellings_end_up_as_one_box(raw, expected):
    assert normalize_box(raw) == expected


FREE_TEXT_CASES = [
    ("Kiste 3", ("B03", None)),
    ("Box 3, Fach 2", ("B03", "2")),
    ("B03/2", ("B03", "2")),
    ("kiste 12 beutel a", ("B12", "A")),
    ("Dachboden Kiste 3", None),
    ("Kiste 3 oder 4 im Keller", None),
    ("Dachboden", None),
    ("3", None),
]


@pytest.mark.parametrize(("raw", "expected"), FREE_TEXT_CASES)
def test_free_text_is_only_split_when_unambiguous(raw, expected):
    assert parse_free_text(raw) == expected


def test_sku_grows_past_four_digits():
    assert sku_for(42) == "L-0042"
    assert sku_for(12345) == "L-12345"


# ── Zahlen und falsche Typen im JSON ────────────────────────────────


@pytest.fixture
async def client(db):
    app = FastAPI()
    app.include_router(inventory.router, prefix="/api/inventory")
    app.dependency_overrides[get_session] = lambda: db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


RADIO = {"item_type": "GENERIC", "set_name": "Radio", "buy_date": "2026-01-10"}
WRONG_TYPES = [True, 2.5, -3, [3], {"nr": 3}]


async def test_numbers_as_place_work_like_text(client):
    created = await client.post("/api/inventory/", json={**RADIO, "location_box": 3, "location_slot": 2})
    assert created.status_code == 200, created.text
    assert (created.json()["location_box"], created.json()["location_slot"]) == ("B03", "2")

    url = f"/api/inventory/{created.json()['id']}"
    # 0 ist ein Fach, kein leerer Wert
    changed = await client.patch(url, json={"location_box": 12, "location_slot": 0})
    assert changed.status_code == 200, changed.text
    assert (changed.json()["location_box"], changed.json()["location_slot"]) == ("B12", "0")

    cleared = await client.patch(url, json={"location_box": None, "location_slot": None})
    assert (cleared.json()["location_box"], cleared.json()["location_slot"]) == (None, None)


@pytest.mark.parametrize("field", ["location_box", "location_slot"])
@pytest.mark.parametrize("value", WRONG_TYPES, ids=repr)
async def test_other_types_as_place_are_422(client, db, field, value):
    assert (await client.post("/api/inventory/", json={**RADIO, field: value})).status_code == 422

    item = await _add(db)
    assert (await client.patch(f"/api/inventory/{item.id}", json={field: value})).status_code == 422
    assert (_row(db, item.id).location_box, _row(db, item.id).location_slot) == ("B03", "2")


# ── SKU ─────────────────────────────────────────────────────────────


async def test_every_new_item_gets_its_own_permanent_sku(db):
    first, second = await _add(db), await _add(db)
    assert (first.sku, second.sku) == (sku_for(first.id), sku_for(second.id))
    assert first.sku != second.sku

    updated = await update_inventory_item(first.id, InventoryUpdate(set_name="Neuer Name"), db)
    assert updated.sku == first.sku
    assert _row(db, first.id).sku == first.sku  # wirklich gespeichert, nicht nur am Objekt


async def test_split_part_gets_a_new_sku_but_keeps_the_place(db):
    item = await _add(db, quantity=3)
    part = await split_inventory_item(item.id, SplitRequest(split_quantity=1), db)
    assert part.sku not in (None, item.sku)
    assert (part.location_box, part.location_slot) == ("B03", "2")


async def test_item_without_sku_from_old_code_gets_one_on_save(db):
    item = await _add(db)
    db.sync.execute(sa.update(InventoryItem).where(InventoryItem.id == item.id).values(sku=None))
    db.sync.expire_all()
    updated = await update_inventory_item(item.id, InventoryUpdate(location_box="B03"), db)
    assert updated.sku == sku_for(item.id)


# ── Sperre ──────────────────────────────────────────────────────────


def _listing(db, item_id, status, platform="KLEINANZEIGEN"):
    listing = Listing(
        item_id=item_id, platform=platform, status=status, price_type="VB", title="T", body="B", current_price=50.0,
        check_interval_days=14, price_drop_percent=10.0,
    )
    db.sync.add(listing)
    db.sync.commit()
    db.sync.refresh(_row(db, item_id))
    return listing


@pytest.mark.parametrize("missing", ["location_box", "sku"])
async def test_no_new_listing_without_location_or_sku(db, missing):
    item = await _add(db)
    draft = _listing(db, item.id, ListingStatus.DRAFT.value)
    setattr(_row(db, item.id), missing, None)
    db.sync.commit()
    expected = "Lagerort fehlt" if missing == "location_box" else "SKU fehlt"

    attempts = [
        lambda: prepare_listing(item.id, ListingPrepareRequest(platform="EBAY", price=50.0), db),
        lambda: create_listing(item.id, ListingCreate(platform="EBAY", current_price=50.0), db),
        lambda: activate_listing(
            item.id, draft.id, ListingActivateRequest(url="https://www.kleinanzeigen.de/s-anzeige/x/1"), db
        ),
    ]
    for attempt in attempts:
        with pytest.raises(HTTPException) as exc:
            await attempt()
        assert exc.value.status_code == 400
        assert expected in exc.value.detail
    assert draft.status == ListingStatus.DRAFT.value

    ebay_draft = _listing(db, item.id, ListingStatus.DRAFT.value, platform="EBAY")
    with pytest.raises(EbayInputError, match=expected):
        check_publishable(ebay_draft, _row(db, item.id))


async def test_slot_is_optional_and_free_text_is_no_location(db):
    without_slot = await _add(db, location_slot=None)
    created = await create_listing(without_slot.id, ListingCreate(platform="KLEINANZEIGEN", current_price=50.0), db)
    assert created.status == ListingStatus.ACTIVE.value

    only_text = await _add(db, location_box=None, location_slot=None, storage_location="Dachboden")
    with pytest.raises(HTTPException, match="Lagerort fehlt"):
        await create_listing(only_text.id, ListingCreate(platform="KLEINANZEIGEN", current_price=50.0), db)


async def test_running_listing_without_location_stays_usable(db):
    item = await _add(db, location_box=None, location_slot=None)
    listing = _listing(db, item.id, ListingStatus.ACTIVE.value)
    for change in ({"current_price": 45.0}, {"status": "PAUSED"}, {"status": "ACTIVE"}):
        await update_listing(item.id, listing.id, ListingUpdate(**change), session=db)
    assert (listing.status, listing.current_price) == (ListingStatus.ACTIVE.value, 45.0)


# ── Pickzeile ───────────────────────────────────────────────────────


async def test_manual_sale_opens_pick_and_shipping_frees_the_place(db):
    item = await _add(db, item_type="LEGO", set_number="42055", set_name="Schaufelradbagger")
    assert await list_picks(db) == []

    await mark_as_sold(item.id, SellRequest(sell_price=400, sell_platform="Kleinanzeigen"), db)
    (pick,) = await list_picks(db)
    assert pick_text(pick) == f"{item.sku} · 42055 Schaufelradbagger · B03/2"

    await ship_item(item.id, db)
    row = _row(db, item.id)
    assert await list_picks(db) == []
    assert row.shipped_at is not None
    assert location_label(row) is None
    assert row.sku == item.sku

    with pytest.raises(HTTPException, match="Schon als verschickt"):
        await ship_item(item.id, db)


async def test_ship_refuses_unsold_unknown_and_old_sales(db):
    held = await _add(db)
    with pytest.raises(HTTPException) as exc:
        await ship_item(held.id, db)
    assert exc.value.status_code == 400
    assert _row(db, held.id).location_box == "B03"

    with pytest.raises(HTTPException) as exc:
        await ship_item(999, db)
    assert exc.value.status_code == 404

    # vor Einfuehrung der Pickzeile verkauft
    _row(db, held.id).status = "SOLD"
    db.sync.commit()
    assert await list_picks(db) == []


def test_pick_text_names_a_missing_place():
    item = InventoryItem(sku="L-0001", set_name="Radio", quantity=2)
    assert pick_text(item) == "L-0001 · 2× Radio · Lagerort fehlt"
    item.storage_location = "Dachboden"
    assert pick_text(item) == "L-0001 · 2× Radio · Dachboden"


# ── Import ──────────────────────────────────────────────────────────


async def test_import_stops_before_writing_when_active_listing_has_no_location(tmp_path, db):
    base = {"item_type": "GENERIC", "set_name": "Radio", "buy_date": "2026-01-10"}
    active = {"platform": "EBAY", "status": "ACTIVE", "price": 10, "url": "https://www.ebay.de/itm/1"}
    manifest = {"mark": "M", "items": [{"key": "A", **base}, {"key": "B", **base, "listings": [active]}]}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(import_inventory.ManifestError, match="B: aktives Listing ohne Lagerort"):
        await import_inventory.run(tmp_path, db, apply=True)
    assert db.sync.scalars(sa.select(InventoryItem)).all() == []


# ── Migration ───────────────────────────────────────────────────────


@pytest.fixture
def migrate():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location("migration_sku", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text(
            "CREATE TABLE inventory_items (id INTEGER PRIMARY KEY, set_name VARCHAR(300) NOT NULL,"
            " status VARCHAR(20) NOT NULL, storage_location VARCHAR(200))"
        ))
        module.op = Operations(MigrationContext.configure(conn))
        yield conn, module
    engine.dispose()


def test_migration_assigns_skus_and_lists_what_it_cannot_split(migrate, caplog):
    conn, module = migrate
    rows = [(42 + n, raw) for n, (raw, _) in enumerate(FREE_TEXT_CASES)] + [(12345, None), (12346, "  ")]
    for item_id, raw in rows:
        conn.execute(
            sa.text("INSERT INTO inventory_items VALUES (:id, 'Set', 'SOLD', :raw)"), {"id": item_id, "raw": raw}
        )
    with caplog.at_level(logging.INFO, logger="alembic.runtime.migration"):
        module.upgrade()

    stored = {r.id: r for r in conn.execute(sa.text("SELECT * FROM inventory_items"))}
    for n, (raw, expected) in enumerate(FREE_TEXT_CASES):
        row = stored[42 + n]
        assert row.sku == sku_for(row.id)
        # Migration und App zerlegen gleich, der Freitext bleibt fuer den Rollback stehen.
        assert (row.location_box, row.location_slot) == (expected or (None, None)), raw
        assert row.storage_location == raw
        assert row.pick_requested_at is None
        assert (f"{row.sku} Set: {raw!r}" in caplog.text) is (expected is None)
    assert stored[12345].sku == "L-12345"
    assert "Lagerort uebernommen: 4. Pruefliste: 4." in caplog.text
    with pytest.raises(sa.exc.IntegrityError):
        conn.execute(sa.text("INSERT INTO inventory_items (id, set_name, status, sku) VALUES (1, 'x', 'x', 'L-0042')"))


def test_migration_columns_match_the_model_and_downgrade_removes_them(migrate):
    conn, module = migrate
    module.upgrade()
    created = {c["name"]: c for c in inspect(conn).get_columns("inventory_items")}
    for name in ("sku", "location_box", "location_slot", "pick_requested_at", "shipped_at"):
        column = InventoryItem.__table__.c[name]
        assert str(created[name]["type"]) == str(column.type)
        assert created[name]["nullable"] and column.nullable
    module.downgrade()
    assert {c["name"] for c in inspect(conn).get_columns("inventory_items")} == {
        "id", "set_name", "status", "storage_location"
    }
