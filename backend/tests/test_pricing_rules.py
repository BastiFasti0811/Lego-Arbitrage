"""Preisregeln nach Delta-Prompt (#48): Untergrenze, Zeitregel, 1x pro Woche,
Aufrufe-Sperre, Mindest-Stichprobe, Grund je Aenderung, Automatik nach 20 Bestaetigungen."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.api.routes.listings import (
    ListingPrepareRequest,
    ListingUpdate,
    accept_suggestion,
    due_adjustments,
    prepare_listing,
    update_listing,
)
from app.api.routes.settings import SettingUpdate, update_settings
from app.models.listing import Listing, ListingPriceChange, PriceChangeSource
from app.models.settings import AppSetting
from app.scrapers.base import ScrapedPrice
from app.services import auto_pricing, ebay_listing
from app.services.ebay_api import EbayClient
from app.services.ka_posting import request_posting
from app.services.listing_prepare import start_price
from app.services.listing_rules import (
    DropBlock,
    apply_price_change,
    cost_floor,
    default_min_price,
    evaluate_drop,
    round_price,
)
from app.services.pricing_rules import DEFAULT_RULES, AutoPricing, PricingRules, load_rules, parse_rule
from app.services.sales_mode import SalesMode
from app.tasks import listing_check as listing_check_task
from app.tasks.update_inventory import _record_sold_sample
from tests.test_ebay_listing import CONFIG, FakeEbay, _fresh_token_cache, _published, db, photo_root

__all__ = ["_fresh_token_cache", "db", "photo_root"]  # Fixtures

NOW = datetime(2027, 1, 22, 7, 5, tzinfo=UTC)


def _listing(*, price=100.0, days=21, floor=None, changes=(), views=None, watchers=None, percent=5.0):
    return SimpleNamespace(
        id=1,
        platform="KLEINANZEIGEN",
        current_price=price,
        min_price=floor,
        listed_at=(NOW - timedelta(days=days)).date(),
        check_interval_days=21,
        price_drop_percent=percent,
        price_changes=list(changes),
        view_count=views,
        watcher_count=watchers,
        next_check_at=None,
        suggested_price=None,
        suggestion_reason=None,
        suggestion_at=None,
        snoozed_until=None,
        floor_notified_at=None,
    )


def _change(days_ago, old=105.0, new=100.0, source="SUGGESTION"):
    return SimpleNamespace(changed_at=NOW - timedelta(days=days_ago), old_price=old, new_price=new, source=source)


def _drop(listing, costs=50.0, rules=DEFAULT_RULES):
    return evaluate_drop(listing, NOW, costs=costs, rules=rules)


# ── Zeitregel ────────────────────────────────────────────────────────


@pytest.mark.parametrize("days", [0, 14, 20])
def test_no_drop_before_21_days(days):
    assert _drop(_listing(days=days)).block == DropBlock.TOO_EARLY


def test_first_drop_after_21_days_is_five_percent():
    suggestion = _drop(_listing(days=21)).suggestion
    assert suggestion.price == 95.0
    assert "21 Tage online ohne Verkauf" in suggestion.reason and "um 5 %" in suggestion.reason


def test_an_old_listing_still_drops_only_one_step():
    assert _drop(_listing(days=200)).suggestion.price == 95.0


# ── 1x pro Woche ─────────────────────────────────────────────────────


@pytest.mark.parametrize(("days_ago", "blocked"), [(1, True), (6.9, True), (7, False), (30, False)])
def test_at_most_one_drop_per_week(days_ago, blocked):
    decision = _drop(_listing(days=60, changes=[_change(days_ago)]))
    assert (decision.block == DropBlock.RECENT_CHANGE) is blocked
    assert (decision.suggestion is None) is blocked


def test_a_manual_change_also_starts_the_week():
    assert _drop(_listing(days=60, changes=[_change(2, source="MANUAL")])).block == DropBlock.RECENT_CHANGE


@pytest.mark.parametrize(("days", "expected_days"), [(3, 18), (40, 7)])
def test_next_check_respects_both_time_rules(days, expected_days):
    listing = _listing(days=days)
    apply_price_change(listing, 90.0, NOW, reason="x", source=PriceChangeSource.MANUAL)
    assert (listing.next_check_at.date() - NOW.date()).days == expected_days


# ── Untergrenze ──────────────────────────────────────────────────────


def _bought(price=100.0, shipping=0.0):
    return SimpleNamespace(buy_price=price, buy_shipping=shipping)


def test_floor_covers_purchase_margin_shipping_and_fees():
    item = _bought(100.0, 5.0)
    assert cost_floor(item, "KLEINANZEIGEN", 6.19) == 121.69  # 105 x 1,1 + 6,19
    assert cost_floor(item, "EBAY", 6.19) == 121.69  # privat ohne Gebuehr
    floor = cost_floor(item, "EBAY", 6.19, PricingRules(sales_mode=SalesMode.COMMERCIAL))
    assert floor == 138.8  # (121,69 + 0,45) / (1 - 0,12)
    left = floor - floor * 0.12 - 0.45 - 6.19 - 105
    assert left == pytest.approx(10.5, abs=0.01)  # genau die Marge bleibt


def test_unknown_parcel_uses_the_flat_shipping_rate():
    assert cost_floor(_bought(), "KLEINANZEIGEN", None) == 116.99


def test_margin_is_a_parameter():
    assert cost_floor(_bought(), "KLEINANZEIGEN", 0, PricingRules(min_margin_percent=30)) == 130.0


def test_a_gift_has_a_floor_but_an_unknown_price_has_none():
    assert cost_floor(_bought(0.0), "KLEINANZEIGEN", 5.0) == 5.0
    assert cost_floor(_bought(None), "KLEINANZEIGEN", 5.0) is None
    assert default_min_price(50.0, None) is None
    assert default_min_price(50.0, 30.0) == 30.0
    # Verkauf unter den Kosten: keine Sperre fuer Aenderungen von Hand.
    assert default_min_price(50.0, 80.0) is None


def test_drop_stops_at_the_floor():
    suggestion = _drop(_listing(), costs=97.5).suggestion
    assert suggestion.price == 97.5
    assert "Untergrenze 97,50 €" in suggestion.reason
    assert _drop(_listing(), costs=100.0).block == DropBlock.AT_FLOOR
    assert _drop(_listing(), costs=140.0).block == DropBlock.AT_FLOOR


def test_the_higher_of_own_and_cost_floor_counts():
    assert _drop(_listing(floor=98.0), costs=50.0).suggestion.price == 98.0
    assert _drop(_listing(floor=50.0), costs=98.0).suggestion.price == 98.0


def test_without_purchase_price_there_is_no_drop_even_with_own_floor():
    assert _drop(_listing(floor=50.0), costs=None).block == DropBlock.NO_PURCHASE_PRICE


# ── Aufrufe, Hoechstzahl, Rundung ────────────────────────────────────


@pytest.mark.parametrize(("views", "watchers"), [(1, None), (None, 1), (12, 0)])
def test_views_or_watchers_block_the_drop(views, watchers):
    assert _drop(_listing(views=views, watchers=watchers)).block == DropBlock.INTEREST


@pytest.mark.parametrize("value", [None, 0])
def test_unknown_or_zero_interest_does_not_block(value):
    assert _drop(_listing(views=value, watchers=value)).suggestion is not None


def test_max_drops_ignores_manual_changes_and_raises():
    rules = PricingRules(max_drops=2)
    manual = [_change(50, source="MANUAL"), _change(40, old=90, new=100)]
    assert _drop(_listing(days=90, changes=[*manual, _change(20)]), rules=rules).suggestion
    changes = [*manual, _change(20), _change(10, source="AUTO")]
    assert _drop(_listing(days=90, changes=changes), rules=rules).block == DropBlock.MAX_DROPS


@pytest.mark.parametrize(
    ("price", "expected"), [(120.0, 114.0), (45.0, 43.0), (50.0, 48.0), (15.0, 14.25), (5.0, 4.75)]
)
def test_rounding_never_drops_more_than_five_percent(price, expected):
    target = _drop(_listing(price=price), costs=1.0).suggestion.price
    assert target == expected
    assert target >= round(price * 0.95, 2)


def test_rounding_step_is_a_parameter():
    assert round_price(112.0, 120.0, 5) == 115.0
    assert round_price(112.01, 120.0, 1) == 113.0


# ── Startpreis: Mindest-Stichprobe ───────────────────────────────────


def _item(*, median=100.0, sample=5, age_days=1, condition="NEW_SEALED", item_type="LEGO", market=None, buy=40.0):
    return SimpleNamespace(
        item_type=item_type,
        condition=condition,
        sold_median_price=median,
        sold_sample_size=sample,
        sold_checked_at=NOW - timedelta(days=age_days),
        current_market_price=market,
        market_price_basis="CONSENSUS" if market else None,
        market_price_updated_at=NOW,
        ai_price_min=None,
        ai_price_max=None,
        buy_price=buy,
    )


def test_five_sales_give_the_median_minus_five_percent():
    proposal = start_price(_item(), NOW)
    assert (proposal.price, proposal.from_sales) == (95.0, True)
    assert proposal.note == "Median aus 5 Verkäufen minus 5 %"


def test_used_lego_follows_its_condition():
    assert start_price(_item(condition="USED_COMPLETE"), NOW).price == 67.0  # 70 x 0,95 = 66,50


def test_four_sales_are_only_a_proposal_with_a_note():
    proposal = start_price(_item(sample=4, market=120.0), NOW)
    assert (proposal.price, proposal.from_sales) == (120.0, False)
    assert proposal.note.startswith("Zu wenig Daten (4 von 5 Verkäufen)")


def test_old_sales_do_not_count():
    proposal = start_price(_item(sample=9, age_days=8), NOW)
    assert proposal.from_sales is False
    assert proposal.note.startswith("Verkaufsdaten veraltet (9 Verkäufe)")  # genug, nur zu alt
    assert proposal.price == 60.0  # 1,5-facher Einkaufspreis


def test_nothing_known_means_no_proposal():
    assert start_price(_item(median=None, sample=None, buy=None), NOW) is None


@pytest.mark.parametrize(
    ("source", "mixed", "stored"),
    [("EBAY_SOLD", False, 7), ("EBAY_SOLD", True, None), ("EBAY_ACTIVE", False, None), ("BRICKMERGE", False, None)],
)
def test_only_comparable_sales_are_observations(source, mixed, stored):
    item = SimpleNamespace(sold_sample_size=None)
    _record_sold_sample(
        item, [ScrapedPrice(source=source, price_eur=80.0, sold_count=7, mixed_conditions=mixed)], NOW
    )
    assert item.sold_sample_size == stored


# ── Parameter ────────────────────────────────────────────────────────


def test_defaults_match_the_ticket():
    assert DEFAULT_RULES == PricingRules(
        first_drop_days=21, drop_percent=5, days_between_drops=7, max_drops=6, min_sample=5,
        start_discount_percent=5, round_step=1, min_margin_percent=10,
    )
    columns = Listing.__table__.c
    assert columns.check_interval_days.server_default.arg == "21"
    assert columns.price_drop_percent.server_default.arg == "5"


@pytest.mark.parametrize(
    ("name", "raw"),
    [("days_between_drops", "6"), ("min_sample", "4"), ("max_drops", "2.5"), ("round_step", "0"),
     ("drop_percent", "abc"), ("drop_percent", None), ("drop_percent", "nan")],
)
def test_invalid_parameters_are_rejected(name, raw):
    with pytest.raises(ValueError):
        parse_rule(name, raw)


async def test_saved_parameters_are_used_and_broken_ones_ignored(db):
    db.add(AppSetting(key="pricing_first_drop_days", value="30", category="pricing"))
    db.add(AppSetting(key="pricing_drop_percent", value="3,5", category="pricing"))
    db.add(AppSetting(key="pricing_max_drops", value="kaputt", category="pricing"))
    await db.commit()
    assert await load_rules(db) == replace(DEFAULT_RULES, first_drop_days=30, drop_percent=3.5)


@pytest.mark.parametrize(("key", "value"), [("pricing_drop_percent", "80"), ("auto_pricing", "ja")])
async def test_settings_api_rejects_bad_values(db, key, value):
    with pytest.raises(Exception) as exc:
        await update_settings([SettingUpdate(key=key, value=value)], session=db)
    assert exc.value.status_code == 400


# ── Ablauf mit echten Zeilen ─────────────────────────────────────────


@pytest.fixture
def fake():
    return FakeEbay()


async def _due_offer(db, fake, photo_root, now=None):
    """Laufendes API-Angebot, 30 Tage online, faellig und mit bekanntem Einkaufspreis."""
    listing, item = await _published(db, fake, photo_root)
    item.buy_price = 50.0
    item.buy_shipping = 0.0
    listing.current_price = 200.0
    listing.min_price = None
    listing.check_interval_days, listing.price_drop_percent = 21, 5.0
    # Die Regel zaehlt Tage nach dem UTC-Datum; `date.today()` waere das lokale.
    now = now or datetime.now(UTC)
    listing.listed_at = now.date() - timedelta(days=30)
    listing.next_check_at = now - timedelta(hours=1)
    await db.commit()
    fake.calls.clear()
    return listing, item


async def _confirmed(db, listing, count, now=None):
    long_ago = (now or datetime.now(UTC)) - timedelta(days=100)
    for _ in range(count):  # Erhoehungen, damit sie nicht gegen die Hoechstzahl zaehlen
        db.add(
            ListingPriceChange(
                listing_id=listing.id, changed_at=long_ago, old_price=1.0, new_price=2.0, source="SUGGESTION"
            )
        )
    await db.commit()
    db._session.expire_all()


async def _run_check(monkeypatch, db, fake, *, enabled, now=None, **config):
    db.add(AppSetting(key="auto_pricing", value=str(enabled).lower(), category="pricing"))
    await db.commit()
    plans = []

    async def _send(plan):
        plans.append(plan)
        return True

    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(listing_check_task, "async_session", _Session)
    monkeypatch.setattr(listing_check_task, "send_listing_check", _send)
    monkeypatch.setattr(auto_pricing, "is_configured", lambda: True)
    monkeypatch.setattr(
        auto_pricing,
        "ebay_client",
        lambda: EbayClient(replace(CONFIG, **config), confirmed=True, transport=httpx.MockTransport(fake.handler)),
    )
    await listing_check_task._check_async(now)
    db._session.expire_all()
    return plans[0]


@pytest.mark.parametrize(
    ("enabled", "confirmed", "active"), [(True, 19, False), (True, 20, True), (False, 50, False)]
)
def test_automatic_needs_switch_and_twenty_confirmations(enabled, confirmed, active):
    assert AutoPricing(enabled=enabled, confirmed=confirmed).active is active


@pytest.mark.parametrize(("enabled", "confirmed"), [(False, 20), (True, 19)])
async def test_without_switch_or_confirmations_it_stays_a_proposal(
    monkeypatch, db, fake, photo_root, enabled, confirmed
):
    listing, _item_row = await _due_offer(db, fake, photo_root)
    await _confirmed(db, listing, confirmed)

    plan = await _run_check(monkeypatch, db, fake, enabled=enabled)

    assert (listing.current_price, listing.suggested_price) == (200.0, 190.0)
    assert plan.applied == [] and fake.calls == []


# Kurz nach Mitternacht liegt das Berliner Datum einen Tag vor dem UTC-Datum (#98).
@pytest.mark.parametrize("clock", ["00:30", "12:00"])
async def test_automatic_drop_goes_to_ebay_and_is_logged(monkeypatch, db, fake, photo_root, clock):
    now = datetime.fromisoformat(f"2027-01-22T{clock}+01:00").astimezone(UTC)  # wie im Task
    listing, _item_row = await _due_offer(db, fake, photo_root, now)
    await _confirmed(db, listing, 20, now)

    plan = await _run_check(monkeypatch, db, fake, enabled=True, now=now)

    assert (listing.current_price, listing.suggested_price) == (190.0, None)
    change = listing.price_changes[-1]
    assert (change.old_price, change.new_price, change.source) == (200.0, 190.0, "AUTO")
    assert change.reason.startswith("Automatik: 30 Tage online")
    assert [e.listing_id for e in plan.applied] == [listing.id] and plan.suggestions == []
    assert any(call.method == "POST" for call in fake.calls)


async def test_dry_run_or_foreign_listing_stays_a_proposal(monkeypatch, db, fake, photo_root):
    listing, _item_row = await _due_offer(db, fake, photo_root)
    await _confirmed(db, listing, 20)

    plan = await _run_check(monkeypatch, db, fake, enabled=True, dry_run=True)

    assert (listing.current_price, listing.suggested_price) == (200.0, 190.0)
    assert plan.applied == [] and len(plan.suggestions) == 1


async def test_kleinanzeigen_is_never_changed_automatically(monkeypatch, db, fake, photo_root):
    listing, _item_row = await _due_offer(db, fake, photo_root)
    listing.platform = "KLEINANZEIGEN"
    await _confirmed(db, listing, 20)
    assert not ebay_listing.is_api_listing(listing)

    await _run_check(monkeypatch, db, fake, enabled=True)

    assert (listing.current_price, listing.suggested_price) == (200.0, 190.0)
    assert fake.calls == []


async def _manual_offer(db, fake, photo_root):
    listing, item = await _due_offer(db, fake, photo_root)
    listing.platform = "KLEINANZEIGEN"
    listing.ebay_offer_id = None
    await db.commit()
    return listing, item


async def test_every_change_is_logged_with_a_reason(db, fake, photo_root):
    listing, item = await _manual_offer(db, fake, photo_root)
    await update_listing(item.id, listing.id, ListingUpdate(current_price=180.0), session=db)
    await update_listing(
        item.id, listing.id, ListingUpdate(current_price=170.0, price_reason="Karton beschädigt"), session=db
    )
    listing.suggested_price, listing.suggestion_reason = 160.0, "30 Tage online"
    await db.commit()
    await accept_suggestion(item.id, listing.id, session=db)

    rows = db._session.execute(select(ListingPriceChange).order_by(ListingPriceChange.id)).scalars()
    assert [(r.old_price, r.new_price, r.reason, r.source) for r in rows] == [
        (200.0, 180.0, "Von Hand geändert", "MANUAL"),
        (180.0, 170.0, "Karton beschädigt", "MANUAL"),
        (170.0, 160.0, "30 Tage online", "SUGGESTION"),
    ]
    assert (await due_adjustments(session=db)).auto_pricing.confirmed == 1


async def test_accept_rechecks_the_cost_floor(db, fake, photo_root):
    listing, item = await _manual_offer(db, fake, photo_root)
    listing.suggested_price = 190.0
    item.buy_price = 180.0  # nach dem Vorschlag nachgetragen
    await db.commit()
    with pytest.raises(Exception) as exc:
        await accept_suggestion(item.id, listing.id, session=db)
    assert exc.value.status_code == 400 and "Kosten-Untergrenze" in exc.value.detail


async def test_overview_names_why_nothing_happens(db, fake, photo_root):
    listing, item = await _manual_offer(db, fake, photo_root)
    item.buy_price = None
    await db.commit()
    [entry] = (await due_adjustments(session=db)).blocked
    assert entry.block == DropBlock.NO_PURCHASE_PRICE

    item.buy_price = 50.0
    await update_listing(item.id, listing.id, ListingUpdate(watcher_count=2), session=db)
    [entry] = (await due_adjustments(session=db)).blocked
    assert entry.block == DropBlock.INTEREST and entry.listing.watcher_count == 2
    assert listing.engagement_at is not None


async def test_proposed_start_price_keeps_its_note_until_confirmed(monkeypatch, db, fake, photo_root):
    listing, item = await _manual_offer(db, fake, photo_root)
    db._session.delete(listing)
    item.condition = "NEW_SEALED"
    item.current_market_price = 90.0
    await db.commit()
    db._session.expire_all()

    prepared = await prepare_listing(item.id, ListingPrepareRequest(platform="KLEINANZEIGEN"), session=db)
    assert prepared.listing.price_note.startswith("Zu wenig Daten (0 von 5 Verkäufen)")
    assert prepared.listing.price_note in prepared.warning

    draft = db._session.get(Listing, prepared.listing.id)
    # Auch wer ohne Freigabe je Anzeige einstellt, bestaetigt vorgeschlagene Preise einzeln.
    db.add(AppSetting(key="ka_autopost_without_approval", value="true", category="kleinanzeigen"))
    monkeypatch.setattr("app.services.ka_posting.APPROVAL_FREE_AFTER", 0)
    await db.commit()
    job = await request_posting(db, draft, item, dry_run=False, now=datetime.now(UTC))
    assert job.status == "REQUESTED"
    db._session.rollback()

    response = await update_listing(item.id, draft.id, ListingUpdate(current_price=90.0), session=db)
    assert response.price_note is None
    job = await request_posting(db, draft, item, dry_run=False, now=datetime.now(UTC))
    assert job.status == "APPROVED"
