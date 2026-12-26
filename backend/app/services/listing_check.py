"""Tages-Check der eigenen Listings — die DB-freie Planung.

Der Celery-Task (`app.tasks.listing_check`) laedt die Inventarposten samt
Listings, ruft `plan_listing_check` auf und verschickt das Ergebnis. Alles hier
arbeitet auf bereits geladenen Objekten, damit es ohne Datenbank testbar ist.

Was der Check tut (Spec `docs/superpowers/specs/2026-08-30-inventar-fuer-alles-design.md`):
- faellige ACTIVE-Listings ohne offenen Vorschlag bekommen einen Preisvorschlag
  (`evaluate_drop`: 21 Tage, 5 %, 1x pro Woche, nie unter der Untergrenze),
- ein Listing an der Untergrenze bekommt genau einen Hinweis,
- verkaufte Posten mit noch laufender Anzeige werden angemahnt.

Die Planung aendert keine Anzeige und keinen Preis. Mit `auto_pricing` fuehrt
`app.services.auto_pricing` neue Vorschlaege auf eBay aus (ADR 0002).
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType

from app.models.inventory import InventoryStatus
from app.models.listing import ListingStatus
from app.services.listing_rules import (
    DropBlock,
    as_utc,
    cost_floor,
    effective_floor,
    evaluate_drop,
    is_snoozed,
    set_suggestion,
)
from app.services.pricing_rules import DEFAULT_RULES, PricingRules

_ONLINE = (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value)


@dataclass
class CheckEntry:
    """Eine Zeile der Sammelnachricht und der Uebersicht."""

    item_id: int
    listing_id: int
    label: str
    platform: str
    url: str | None
    current_price: float | None
    min_price: float | None = None
    suggested_price: float | None = None
    reason: str | None = None
    days_online: int | None = None
    is_new: bool = False
    auto_error: str | None = None  # warum die Automatik auf eBay gescheitert ist


@dataclass
class CheckPlan:
    checked: int = 0
    new_suggestions: int = 0
    suggestions: list[CheckEntry] = field(default_factory=list)  # neue + weiter offene, nicht gesnoozt
    # Posten und Listing zu jedem neuen Vorschlag, fuer die Automatik.
    new_pairs: list[tuple] = field(default_factory=list)
    applied: list[CheckEntry] = field(default_factory=list)  # von der Automatik auf eBay gesenkt
    floor_hints: list[CheckEntry] = field(default_factory=list)  # erstmals an der Untergrenze
    sold_leftovers: list[CheckEntry] = field(default_factory=list)  # verkauft, Anzeige laeuft noch
    snoozed: int = 0
    # Listings, deren floor_notified_at dieser Lauf gesetzt hat. Kommt die
    # Nachricht nicht an, setzt der Task sie zurueck, damit der Hinweis nicht verloren geht.
    floor_listings: list = field(default_factory=list)

    @property
    def has_news(self) -> bool:
        return bool(self.suggestions or self.applied or self.floor_hints or self.sold_leftovers)


def item_label(item) -> str:
    if item.set_number and item.set_number not in (item.set_name or ""):
        return f"{item.set_number} {item.set_name}"
    return item.set_name


def days_online(listing, now: datetime) -> int | None:
    if listing.listed_at is None:
        return None
    return max(0, (now.date() - listing.listed_at).days)


def is_due(listing, now: datetime) -> bool:
    next_check_at = as_utc(listing.next_check_at)
    return (
        listing.status == ListingStatus.ACTIVE.value
        and next_check_at is not None
        and next_check_at <= now
        and listing.suggested_price is None
        and not is_snoozed(listing, now)
    )


def _entry(item, listing, now: datetime, *, is_new: bool = False, floor: float | None = None) -> CheckEntry:
    return CheckEntry(
        item_id=item.id,
        listing_id=listing.id,
        label=item_label(item),
        platform=listing.platform,
        url=listing.url,
        current_price=listing.current_price,
        min_price=listing.min_price if floor is None else floor,
        suggested_price=listing.suggested_price,
        reason=listing.suggestion_reason,
        days_online=days_online(listing, now),
        is_new=is_new,
    )


def plan_listing_check(
    items,
    now: datetime,
    rules: PricingRules = DEFAULT_RULES,
    shipping_costs: Mapping[int, float | None] = MappingProxyType({}),
) -> CheckPlan:
    """Ein Lauf ueber alle Posten. Aendert nur die Vorschlags- und Hinweisfelder.

    `shipping_costs`: Versandpreis je Listing-ID (`shipping_costs_for_active`)."""
    plan = CheckPlan()
    for item in items:
        if item.status == InventoryStatus.SOLD.value:
            for listing in item.listings:
                if listing.status in _ONLINE:
                    plan.sold_leftovers.append(_entry(item, listing, now))
            continue
        if item.status != InventoryStatus.HOLDING.value:
            continue

        for listing in item.listings:
            if listing.status != ListingStatus.ACTIVE.value:
                continue
            if is_due(listing, now):
                plan.checked += 1
                costs = cost_floor(item, listing.platform, shipping_costs.get(listing.id), rules)
                decision = evaluate_drop(listing, now, costs=costs, rules=rules)
                if decision.block == DropBlock.AT_FLOOR:
                    if listing.floor_notified_at is None:
                        listing.floor_notified_at = now
                        plan.floor_listings.append(listing)
                        plan.floor_hints.append(_entry(item, listing, now, floor=effective_floor(listing, costs)))
                    continue
                if decision.suggestion is not None:
                    set_suggestion(listing, decision.suggestion, now)
                    plan.new_suggestions += 1
                    plan.new_pairs.append((item, listing))
                    plan.suggestions.append(_entry(item, listing, now, is_new=True))
                continue
            if listing.suggested_price is not None:
                if is_snoozed(listing, now):
                    plan.snoozed += 1
                else:
                    plan.suggestions.append(_entry(item, listing, now))
    plan.suggestions.sort(key=lambda entry: (not entry.is_new, -(entry.days_online or 0), entry.listing_id))
    return plan


def revert_floor_hints(plan: CheckPlan) -> None:
    """Nachricht nicht angekommen: Hinweis beim naechsten Lauf erneut versuchen."""
    for listing in plan.floor_listings:
        listing.floor_notified_at = None
