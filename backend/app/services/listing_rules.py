"""Reine Regel-Logik fuer Listings — ohne DB, damit direkt testbar.

Oben Rundung, Kosten-Untergrenze und der manuelle Lifecycle, unten die
Senkungsregel des Tages-Checks (#48). Alles hier schlaegt nur vor; wer
ausfuehrt, steht in ADR 0002. Parameter: `pricing_rules.py`.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from enum import StrEnum

from app.config import settings
from app.models.listing import ListingPlatform, ListingPriceChange, PriceChangeSource, PriceType
from app.services.pricing_rules import DEFAULT_RULES, PricingRules

# Laengstes Beschreibungsfeld, das Kleinanzeigen annimmt.
KA_BODY_MAX = 4000
_CENT = Decimal("0.01")


def round_price(value: float, below: float, step: float) -> float:
    """Auf den Rundungsschritt aufrunden, damit die Rundung nie mehr nachlaesst als
    die Regel. Kaeme dabei `below` oder mehr heraus (kleine Preise), gilt der Cent-Betrag."""
    exact, unit = Decimal(str(value)), Decimal(str(step))
    rounded = (exact / unit).to_integral_value(rounding=ROUND_CEILING) * unit
    if rounded >= Decimal(str(below)):
        rounded = exact
    return float(rounded.quantize(_CENT, rounding=ROUND_HALF_UP))


def platform_fee(platform: str) -> tuple[float, float]:
    """Anteilige und feste Verkaufsgebuehr. Kleinanzeigen: privat kostenlos."""
    if platform != ListingPlatform.EBAY.value:
        return 0.0, 0.0
    return (
        settings.ebay_provision_rate + settings.ebay_payment_rate,
        settings.ebay_provision_fixed + settings.ebay_payment_fixed,
    )


def cost_floor(item, platform: str, shipping_cost: float | None, rules: PricingRules = DEFAULT_RULES) -> float | None:
    """Kosten-Untergrenze je Stueck: Einkauf, Mindestmarge, Versand und Gebuehren.

    None ohne Einkaufspreis. `shipping_cost` None (Paketmasse unbekannt) rechnet
    mit der Versandpauschale, damit die Grenze nicht zu tief liegt."""
    if item.buy_price is None:
        return None
    invested = item.buy_price + (item.buy_shipping or 0)
    shipping = settings.ebay_shipping_cost if shipping_cost is None else shipping_cost
    rate, fixed = platform_fee(platform)
    floor = (invested * (1 + rules.min_margin_percent / 100) + shipping + fixed) / (1 - rate)
    # Erst Float-Rauschen weg, dann aufrunden: die Grenze deckt die Kosten auf den Cent.
    return float(Decimal(str(round(floor, 6))).quantize(_CENT, rounding=ROUND_CEILING))


def default_min_price(price: float, floor: float | None) -> float | None:
    """Vorbelegung der Schmerzgrenze: die Kosten-Untergrenze.

    None ohne Einkaufspreis und beim Verkauf unter den Kosten. Dann ist der Preis
    eine Entscheidung von Hand und bleibt es; `evaluate_drop` rechnet die Kosten
    immer frisch mit und schlaegt nichts Tieferes vor."""
    return floor if floor is not None and floor < price else None


def default_price_type(platform: str) -> str:
    return PriceType.VB.value if platform == ListingPlatform.KLEINANZEIGEN.value else PriceType.FIXED.value


def compute_next_check(listed_at: date, interval_days: int) -> datetime:
    """Faelligkeit zaehlt ab dem Einstell-Datum, auch bei nachtraeglicher Erfassung."""
    return datetime(listed_at.year, listed_at.month, listed_at.day, tzinfo=UTC) + timedelta(days=interval_days)


def validate_activation(platform: str, price: float | None, min_price: float | None) -> str | None:
    if platform not in (p.value for p in ListingPlatform):
        return f"Unbekannte Plattform: {platform}"
    if not price or price <= 0:
        return "Preis muss groesser 0 sein"
    if min_price is None:
        return None  # siehe default_min_price
    if min_price <= 0:
        return "Schmerzgrenze muss groesser 0 sein"
    if min_price > price:
        return "Schmerzgrenze liegt ueber dem Startpreis"
    return None


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite liefert naive Zeitstempel; alles hier rechnet in UTC."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def apply_price_change(
    listing,
    new_price: float,
    now: datetime,
    *,
    reason: str,
    source: PriceChangeSource,
    rules: PricingRules = DEFAULT_RULES,
) -> ListingPriceChange | None:
    """Preisaenderung = Anpassung passiert: Event mit Grund schreiben, Check neu planen."""
    if listing.current_price == new_price:
        return None
    change = ListingPriceChange(
        listing_id=listing.id,
        changed_at=now,
        old_price=listing.current_price,
        new_price=new_price,
        reason=reason,
        source=source.value,
    )
    listing.current_price = new_price
    listing.next_check_at = now + timedelta(days=rules.days_between_drops)
    if listing.listed_at is not None:
        first_drop = compute_next_check(listing.listed_at, listing.check_interval_days)
        listing.next_check_at = max(listing.next_check_at, first_drop)
    # Ein offener Vorschlag bezog sich auf den alten Preis und ist damit erledigt.
    clear_suggestion(listing)
    # Wieder ueber der Schmerzgrenze: der naechste Hinweis darf wieder kommen.
    if listing.min_price is None or new_price > listing.min_price:
        listing.floor_notified_at = None
    return change


# ── Tages-Check ───────────────────────────────────────────────────────

SNOOZE_DAYS = 3  # "Spaeter" — fest verdrahtet (Spec)


class DropBlock(StrEnum):
    """Warum es fuer ein Listing gerade keine Preissenkung gibt."""

    OFF = "OFF"  # kein Preis oder 0 % Senkung
    TOO_EARLY = "TOO_EARLY"  # noch keine 21 Tage online
    RECENT_CHANGE = "RECENT_CHANGE"  # letzte Preisaenderung vor weniger als einer Woche
    NO_PURCHASE_PRICE = "NO_PURCHASE_PRICE"
    INTEREST = "INTEREST"  # Aufrufe oder Beobachter
    MAX_DROPS = "MAX_DROPS"
    AT_FLOOR = "AT_FLOOR"


@dataclass(frozen=True)
class PriceSuggestion:
    price: float
    reason: str


@dataclass(frozen=True)
class DropDecision:
    """Entweder ein Vorschlag oder der Grund, warum es keinen gibt."""

    suggestion: PriceSuggestion | None = None
    block: DropBlock | None = None


def _euro(value: float) -> str:
    return f"{value:.0f}" if float(value).is_integer() else f"{value:.2f}".replace(".", ",")


def effective_floor(listing, costs: float | None) -> float | None:
    """Die hoehere aus eigener Schmerzgrenze und Kosten-Untergrenze."""
    return max((x for x in (listing.min_price, costs) if x is not None), default=None)


def is_at_floor(listing, costs: float | None = None) -> bool:
    floor = effective_floor(listing, costs)
    return floor is not None and listing.current_price is not None and listing.current_price <= floor


def is_snoozed(listing, now: datetime) -> bool:
    snoozed_until = as_utc(listing.snoozed_until)
    return snoozed_until is not None and snoozed_until > now


def has_interest(listing) -> bool:
    """Aufrufe oder Beobachter sperren die Senkung."""
    return (listing.view_count or 0) > 0 or (listing.watcher_count or 0) > 0


def last_change_at(listing) -> datetime | None:
    return max((as_utc(change.changed_at) for change in listing.price_changes or []), default=None)


def count_drops(listing) -> int:
    """Senkungen nach Regel. Von Hand gesenkte Preise zaehlen nicht, Altbestand ohne Herkunft schon."""
    return sum(
        1
        for change in listing.price_changes or []
        if change.new_price < change.old_price and change.source != PriceChangeSource.MANUAL.value
    )


def evaluate_drop(
    listing, now: datetime, *, costs: float | None, rules: PricingRules = DEFAULT_RULES
) -> DropDecision:
    """Die Senkungsregel (#48). `costs` ist die Kosten-Untergrenze, None ohne Einkaufspreis.

    Genau eine Stufe je Lauf: auch eine lange liegengebliebene Anzeige faellt nie
    um mehr als `price_drop_percent` auf einmal."""
    price = listing.current_price
    if not price or price <= 0 or listing.price_drop_percent <= 0 or listing.listed_at is None:
        return DropDecision(block=DropBlock.OFF)
    if now < compute_next_check(listing.listed_at, listing.check_interval_days):
        return DropDecision(block=DropBlock.TOO_EARLY)
    changed_at = last_change_at(listing)
    if changed_at is not None and now < changed_at + timedelta(days=rules.days_between_drops):
        return DropDecision(block=DropBlock.RECENT_CHANGE)
    if costs is None:
        return DropDecision(block=DropBlock.NO_PURCHASE_PRICE)
    floor = effective_floor(listing, costs)
    if price <= floor:
        return DropDecision(block=DropBlock.AT_FLOOR)
    if has_interest(listing):
        return DropDecision(block=DropBlock.INTEREST)
    drops = count_drops(listing)
    if drops >= rules.max_drops:
        return DropDecision(block=DropBlock.MAX_DROPS)

    percent = listing.price_drop_percent
    target = round_price(price * (1 - percent / 100), price, rules.round_step)
    days = (now.date() - listing.listed_at).days
    reason = f"{days} Tage online ohne Verkauf: Senkung {drops + 1} von {rules.max_drops} um {_euro(percent)} %"
    if target < floor:
        target = floor
        reason += f", begrenzt auf die Untergrenze {_euro(floor)} €"
    if target >= price:  # Cent-Preise, bei denen der Abschlag unter einem Cent liegt
        return DropDecision(block=DropBlock.AT_FLOOR)
    return DropDecision(suggestion=PriceSuggestion(price=target, reason=reason))


def set_suggestion(listing, suggestion: PriceSuggestion, now: datetime) -> None:
    listing.suggested_price = suggestion.price
    listing.suggestion_reason = suggestion.reason
    listing.suggestion_at = now
    listing.snoozed_until = None


def clear_suggestion(listing) -> None:
    listing.suggested_price = None
    listing.suggestion_reason = None
    listing.suggestion_at = None
    listing.snoozed_until = None


def snooze_suggestion(listing, now: datetime) -> None:
    """"Spaeter": Vorschlag bleibt offen, taucht 3 Tage lang nicht in Telegram auf."""
    listing.snoozed_until = now + timedelta(days=SNOOZE_DAYS)


def dismiss_suggestion(listing, now: datetime) -> None:
    """"Verwerfen": Vorschlag weg, Preis bleibt, naechster Check in einem Intervall."""
    clear_suggestion(listing)
    listing.next_check_at = now + timedelta(days=listing.check_interval_days)
