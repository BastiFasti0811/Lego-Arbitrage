"""Posten teilen kopiert Foto-DATEIEN — sonst zeigt der neue Artikel ins Leere,
sobald der alte geloescht wird (Grill-Entscheid Q17)."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.routes.inventory import SplitRequest, copy_item_photos, split_inventory_item


def _photo(filename, sort_order=0):
    return SimpleNamespace(
        filename=filename,
        original_filename=f"orig-{filename}",
        content_type="image/jpeg",
        sort_order=sort_order,
        kind="own",
        source=None,
        source_url=None,
    )


def test_files_are_copied_with_fresh_names(tmp_path):
    source = tmp_path / "1"
    target = tmp_path / "2"
    source.mkdir()
    (source / "a.jpg").write_bytes(b"foto-a")
    (source / "b.jpg").write_bytes(b"foto-b")

    result = copy_item_photos([_photo("a.jpg", 0), _photo("b.jpg", 1)], source, target)

    assert len(result) == 2
    assert result[0]["filename"] != "a.jpg"  # frischer uuid-Name, keine Kollision
    assert (target / result[0]["filename"]).read_bytes() == b"foto-a"
    assert result[0]["sort_order"] == 0
    assert result[1]["sort_order"] == 1
    assert result[0]["original_filename"] == "orig-a.jpg"


def test_missing_source_file_is_skipped(tmp_path):
    source = tmp_path / "1"
    target = tmp_path / "2"
    source.mkdir()

    result = copy_item_photos([_photo("fehlt.jpg")], source, target)

    assert result == []


class _SplitSession:
    def __init__(self, item):
        self._item = item
        self.added = []
        self.rolled_back = False

    async def execute(self, _query):
        item = self._item

        class _Result:
            def scalar_one_or_none(self):
                return item

        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        self.rolled_back = True

    async def refresh(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = 2
        if getattr(obj, "created_at", None) is None:
            obj.created_at = datetime(2026, 8, 30, tzinfo=UTC)


def _source_item(**overrides):
    base = dict(
        id=1,
        item_type="GENERIC",
        set_number=None,
        set_name="Posten",
        product_group="Diverses",
        search_query=None,
        theme=None,
        image_url=None,
        buy_price=90.0,
        buy_shipping=6.0,
        buy_date=date(2026, 8, 1),
        buy_platform=None,
        buy_url=None,
        reference_url=None,
        condition="USED_COMPLETE",
        quantity=3,
        notes=None,
        sku="L-0001",
        location_box="B01",
        location_slot=None,
        storage_location=None,
        package_length_cm=None,
        package_width_cm=None,
        package_height_cm=None,
        package_weight_kg=None,
        market_price_basis=None,
        status="HOLDING",
        current_market_price=None,
        sold_median_price=None,
        sold_sample_size=None,
        sold_checked_at=None,
        market_price_updated_at=None,
        unrealized_profit=None,
        unrealized_roi_percent=None,
        sell_signal_active=False,
        sell_signal_reason=None,
        sell_price=None,
        sell_date=None,
        sell_platform=None,
        realized_profit=None,
        realized_roi_percent=None,
        photos=[],
        listings=[],
    )
    base.update(overrides)
    return SimpleNamespace(**base)


async def test_split_rejects_sold_item():
    session = _SplitSession(_source_item(status="SOLD"))

    with pytest.raises(HTTPException) as exc:
        await split_inventory_item(1, SplitRequest(split_quantity=1), session)

    assert exc.value.status_code == 400


async def test_split_rejects_bad_quantity():
    for bad in (0, 3):
        session = _SplitSession(_source_item())

        with pytest.raises(HTTPException) as exc:
            await split_inventory_item(1, SplitRequest(split_quantity=bad), session)

        assert exc.value.status_code == 400


@pytest.mark.parametrize("split_quantity", [1, 2])
async def test_split_keeps_unit_costs_on_both_parts(split_quantity):
    """buy_price/buy_shipping gelten pro Stueck: Teilen aendert nur die Menge (#40)."""
    item = _source_item(buy_price=17.28, buy_shipping=1.68, quantity=3)
    session = _SplitSession(item)

    response = await split_inventory_item(1, SplitRequest(split_quantity=split_quantity), session)

    assert (item.quantity, item.buy_price, item.buy_shipping) == (3 - split_quantity, 17.28, 1.68)
    assert (response.quantity, response.buy_price, response.buy_shipping) == (split_quantity, 17.28, 1.68)
    assert response.listings == []


async def test_split_keeps_unit_profit_on_both_parts():
    """Marktwert gilt pro Stueck; zu niedrige Kaufkosten ergaeben einen Scheingewinn."""
    item = _source_item(buy_price=10.0, buy_shipping=0.0, quantity=18, current_market_price=19.0)
    session = _SplitSession(item)

    response = await split_inventory_item(1, SplitRequest(split_quantity=1), session)

    assert (item.unrealized_profit, item.unrealized_roi_percent) == (9.0, 90.0)
    assert (response.unrealized_profit, response.unrealized_roi_percent) == (9.0, 90.0)


async def test_split_without_buy_price_stays_without():
    item = _source_item(buy_price=None, buy_shipping=0.0)
    session = _SplitSession(item)

    response = await split_inventory_item(1, SplitRequest(split_quantity=1), session)

    assert item.buy_price is None
    assert response.buy_price is None
    assert response.total_invested is None
