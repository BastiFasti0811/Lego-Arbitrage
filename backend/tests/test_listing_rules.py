from datetime import UTC, date, datetime
from types import SimpleNamespace

from app.models.listing import PriceChangeSource
from app.services.listing_rules import (
    apply_price_change,
    compute_next_check,
    default_price_type,
    validate_activation,
)


def test_default_price_type_by_platform():
    assert default_price_type("KLEINANZEIGEN") == "VB"
    assert default_price_type("EBAY") == "FIXED"


def test_compute_next_check_counts_from_listed_at():
    result = compute_next_check(date(2026, 8, 1), 14)
    assert result == datetime(2026, 8, 15, tzinfo=UTC)


def test_activation_requires_positive_price_and_plausible_min_price():
    assert validate_activation("KLEINANZEIGEN", None, 10.0) is not None
    assert validate_activation("KLEINANZEIGEN", 0, 10.0) is not None
    assert validate_activation("KLEINANZEIGEN", 50.0, 0) is not None
    assert validate_activation("KLEINANZEIGEN", 50.0, None) is None  # Einkaufspreis unbekannt
    assert validate_activation("KLEINANZEIGEN", 50.0, 60.0) is not None  # Schmerzgrenze ueber Startpreis
    assert validate_activation("UNBEKANNT", 50.0, 35.0) is not None
    assert validate_activation("KLEINANZEIGEN", 50.0, 35.0) is None


def _listing(price=50.0, interval=21, min_price=35.0):
    return SimpleNamespace(
        id=1,
        current_price=price,
        listed_at=date(2026, 8, 1),
        check_interval_days=interval,
        next_check_at=None,
        min_price=min_price,
        suggested_price=None,
        suggestion_reason=None,
        suggestion_at=None,
        snoozed_until=None,
        floor_notified_at=None,
    )


def test_apply_price_change_records_old_and_new_and_reschedules():
    listing = _listing()
    now = datetime(2026, 8, 30, 8, 0, tzinfo=UTC)

    change = apply_price_change(listing, 45.0, now, reason="Test", source=PriceChangeSource.MANUAL)

    assert change.old_price == 50.0
    assert change.new_price == 45.0
    assert (change.changed_at, change.reason, change.source) == (now, "Test", "MANUAL")
    assert listing.current_price == 45.0
    assert listing.next_check_at == datetime(2026, 9, 6, 8, 0, tzinfo=UTC)


def test_apply_price_change_ignores_unchanged_price():
    listing = _listing()
    now = datetime(2026, 8, 30, tzinfo=UTC)
    assert apply_price_change(listing, 50.0, now, reason="Test", source=PriceChangeSource.MANUAL) is None
    assert listing.next_check_at is None
