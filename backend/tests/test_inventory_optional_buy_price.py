"""Dachbodenfunde haben keinen Kaufpreis (Spec PR 1, Grill-Entscheid Q4):
ehrlich fehlend schlaegt falsch berechnet — nirgends 0 als Ersatzwert."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from app.api.routes import inventory
from app.api.routes.inventory import (
    SellRequest,
    _recalculate_unrealized_metrics,
    _to_response,
    mark_as_sold,
    portfolio_summary,
)


def _item(**overrides):
    base = dict(
        id=1,
        set_number=None,
        set_name="Bohrmaschine",
        theme=None,
        image_url=None,
        item_type="GENERIC",
        product_group="Elektronik",
        search_query="Bosch PSB 500",
        ai_price_min=None,
        ai_price_max=None,
        ai_analysis_at=None,
        buy_price=None,
        buy_shipping=0.0,
        buy_date=date(2026, 8, 1),
        buy_platform=None,
        buy_url=None,
        reference_url=None,
        condition="USED_COMPLETE",
        quantity=1,
        notes=None,
        sku="L-0001",
        location_box="B01",
        location_slot=None,
        storage_location=None,
        market_price_basis=None,
        photos=[],
        listings=[],
        current_market_price=None,
        market_price_updated_at=None,
        unrealized_profit=None,
        unrealized_roi_percent=None,
        sell_signal_active=False,
        sell_signal_reason=None,
        status="HOLDING",
        sell_price=None,
        sell_date=None,
        sell_platform=None,
        realized_profit=None,
        realized_roi_percent=None,
        created_at=datetime(2026, 8, 1, tzinfo=UTC),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_response_has_no_invented_invest_without_buy_price():
    response = _to_response(_item())
    assert response.buy_price is None
    assert response.total_invested is None


def test_response_still_computes_invest_with_buy_price():
    response = _to_response(_item(buy_price=100.0, buy_shipping=5.0))
    assert response.total_invested == 105.0


def test_unrealized_metrics_skip_items_without_buy_price():
    item = _item(current_market_price=80.0)
    _recalculate_unrealized_metrics(item)
    assert item.unrealized_profit is None
    assert item.unrealized_roi_percent is None


class _ScalarsWrapper:
    def __init__(self, items):
        self._items = items

    def all(self):
        return self._items


class _ExecuteAllResult:
    def __init__(self, items):
        self._items = items

    def scalars(self):
        return _ScalarsWrapper(self._items)


class _SummarySession:
    """Fake session for portfolio_summary: one execute() returning all items."""

    def __init__(self, items):
        self._items = items

    async def execute(self, _query):
        return _ExecuteAllResult(self._items)


@pytest.mark.asyncio
async def test_portfolio_summary_mixes_priced_and_unpriced():
    item_a = _item(status="HOLDING", buy_price=100.0, buy_shipping=5.0, current_market_price=150.0)
    item_b = _item(status="HOLDING", buy_price=None, buy_shipping=0.0, current_market_price=80.0)
    item_c = _item(status="HOLDING", buy_price=50.0, buy_shipping=0.0, current_market_price=None)
    session = _SummarySession([item_a, item_b, item_c])

    summary = await portfolio_summary(session=session)

    # A: (150 - 105) = 45 unrealized; B has no buy_price so its 80 market value must not
    # count as profit; C has no market price so it contributes 0 unrealized.
    assert summary.total_invested == 155.0
    assert summary.current_value == 280.0
    assert summary.unrealized_profit == 45.0
    assert summary.holding_items == 3
    assert summary.sold_items == 0


@pytest.mark.asyncio
async def test_portfolio_summary_multiplies_by_quantity():
    """Kaufkosten und Marktwert gelten pro Stueck, die Summen fuer den ganzen Bestand."""
    summary = await portfolio_summary(session=_SummarySession([
        _item(quantity=3, buy_price=10.0, buy_shipping=2.0, current_market_price=20.0),
        _item(quantity=2, buy_price=None, current_market_price=80.0),
        _item(quantity=4, buy_price=5.0, current_market_price=None),
    ]))

    assert summary.total_invested == 56.0  # 3 * 12 + 4 * 5
    assert summary.current_value == 240.0  # 3 * 20 + 2 * 80 + 4 * 5 (Kaufkosten als Ersatz)
    assert summary.unrealized_profit == 24.0  # 3 * (20 - 12)
    assert summary.unrealized_roi_percent == 42.9
    assert summary.holding_items == 3  # Posten, nicht Stueck


@pytest.mark.asyncio
async def test_portfolio_summary_money_is_unchanged_by_a_split():
    unit = dict(buy_price=17.28, buy_shipping=1.68, current_market_price=24.43)
    whole = await portfolio_summary(session=_SummarySession([_item(quantity=3, **unit)]))
    parts = await portfolio_summary(session=_SummarySession([_item(quantity=2, **unit), _item(quantity=1, **unit)]))

    for field in ("total_invested", "current_value", "unrealized_profit", "unrealized_roi_percent"):
        assert getattr(parts, field) == getattr(whole, field)


@pytest.mark.asyncio
async def test_portfolio_summary_ignores_drafts():
    holding_item = _item(status="HOLDING", buy_price=100.0, buy_shipping=5.0, current_market_price=150.0)
    draft_item = _item(status="DRAFT", buy_price=999.0, buy_shipping=0.0, current_market_price=999.0)
    session = _SummarySession([holding_item, draft_item])

    summary = await portfolio_summary(session=session)

    # Das DRAFT-Item darf in keiner Zahl auftauchen, auch nicht in total_items.
    assert summary.total_items == 1
    assert summary.holding_items == 1
    assert summary.sold_items == 0
    assert summary.total_invested == 105.0
    assert summary.current_value == 150.0
    assert summary.unrealized_profit == 45.0


class _ScalarOneResult:
    def __init__(self, item):
        self._item = item

    def scalar_one_or_none(self):
        return self._item


class _MarkAsSoldSession:
    """Fake session for mark_as_sold: one execute() for _get_item, then commit/refresh/add."""

    def __init__(self, item):
        self._item = item
        self.added: list = []

    async def execute(self, _query):
        return _ScalarOneResult(self._item)

    async def commit(self):
        pass

    async def refresh(self, _item):
        pass

    def add(self, obj):
        self.added.append(obj)


@pytest.mark.asyncio
async def test_mark_as_sold_without_buy_price_sets_no_profit():
    item = _item(buy_price=None, status="HOLDING")
    session = _MarkAsSoldSession(item)
    data = SellRequest(sell_price=42.0)

    result = await mark_as_sold(item_id=1, data=data, session=session)

    assert result.status == "SOLD"
    assert result.realized_profit is None
    assert result.realized_roi_percent is None
    assert session.added == []


@pytest.mark.asyncio
async def test_prepare_generic_without_any_price_asks_for_a_price():
    """Frueher kam hier ein Text mit "Preis: 0€" heraus. Jetzt fragt der Entwurf nach dem Preis."""
    from app.services.listing_prepare import ListingPrepareError, prepare_listing_draft

    item = _item(
        set_number=None,
        set_name="Bohrmaschine",
        buy_price=None,
        current_market_price=None,
        condition="USED_COMPLETE",
    )
    item.ai_price_min = None
    item.ai_price_max = None
    item.sold_median_price = item.sold_sample_size = item.sold_checked_at = None

    with pytest.raises(ListingPrepareError, match="Kein Preis"):
        await prepare_listing_draft(item, "KLEINANZEIGEN")


def test_template_for_generic_item_names_no_set_number():
    from app.services.listing_prepare import template_listing_text

    item = _item(set_number=None, set_name="Bohrmaschine", buy_price=None, condition="USED_COMPLETE")
    text = template_listing_text(item, price=30.0, price_type="VB")

    assert "None" not in text.title
    assert "None" not in text.body
    assert "Bohrmaschine" in text.body


async def _sell(monkeypatch, *, sell_price, **overrides):
    """Verkauf ohne passende Analyse; gibt Antwort und angelegtes DealFeedback zurueck."""

    async def no_analysis(_item, _session):
        return None

    async def feedback_set(_item, _analysis, _session):
        return SimpleNamespace(id=7)

    monkeypatch.setattr(inventory, "_find_matching_analysis", no_analysis)
    monkeypatch.setattr(inventory, "_ensure_feedback_set", feedback_set)
    session = _MarkAsSoldSession(_item(status="HOLDING", **overrides))
    result = await mark_as_sold(item_id=1, data=SellRequest(sell_price=sell_price), session=session)
    [feedback] = session.added
    return result, feedback


async def test_mark_as_sold_subtracts_the_cost_of_every_piece(monkeypatch):
    """sell_price ist der Gesamterloes, Kaufpreis und Versand gelten pro Stueck."""
    result, feedback = await _sell(monkeypatch, sell_price=100.0, quantity=3, buy_price=20.0, buy_shipping=2.0)

    # 100 Erloes - 3 * 22 Kaufkosten - 13,25 Provision - 2,25 Zahlungsgebuehr
    assert result.sell_price == 100.0
    assert result.realized_profit == 18.5
    assert result.realized_roi_percent == 28.0
    # Das DealFeedback kalibriert die Kaufempfehlung und muss dasselbe Ergebnis haben.
    assert (feedback.purchase_price, feedback.purchase_shipping) == (60.0, 6.0)
    assert feedback.actual_profit == pytest.approx(18.5)
    assert feedback.actual_roi == pytest.approx(28.03, abs=0.01)


@pytest.mark.parametrize("quantity", [1, None])
async def test_mark_as_sold_single_piece_is_unchanged(monkeypatch, quantity):
    result, feedback = await _sell(monkeypatch, sell_price=100.0, quantity=quantity, buy_price=20.0, buy_shipping=2.0)

    assert result.realized_profit == 62.5
    assert result.realized_roi_percent == 284.1
    assert (feedback.purchase_price, feedback.purchase_shipping) == (20.0, 2.0)
