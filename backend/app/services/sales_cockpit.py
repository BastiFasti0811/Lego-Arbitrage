"""Verkaufs-Cockpit: was als Naechstes fotografiert und eingestellt wird.

Der Engpass fuers Ziel 30/49 sind Fotos und das Einstellen, nicht die Texte
(Plan KW 45). Dieses Modul liefert dem Inventar-Kopf die Zahlen dazu:

- Lego-Posten im Bestand ohne Foto (hochgeladene Fotos; ein externer Foto-Link
  zaehlt nicht, eingestellt wird nur mit Foto);
- Posten im Bestand ohne Kiste (alle Warengruppen): ohne Lagerort kein Listing;
- Entwuerfe bereit zum Einstellen: Posten im Bestand mit Kiste, ohne laufende
  Anzeige, mit einem DRAFT-Listing mit Preis und mindestens einem Foto;
- Aufgaben "Anzeige einstellen": jeder Kleinanzeigen-Entwurf ohne laufende
  Anzeige, mit dem, was noch fehlt. Die Startseite listet sie (work_tasks), das
  Cockpit zeigt nur die Zahl. Erledigt ist die Aufgabe, sobald die Anzeigen-URL
  eingetragen ist (ADR 0002);
- die naechsten Kandidaten fuer "Inserat vorbereiten": Lego mit Foto
  und Kiste, ohne offenes Listing, hoechster Preisvorschlag zuerst.

Die Regeln fuer "bereit", "ohne Foto" und "ohne Kiste" spiegelt das Frontend in
`frontend/src/pages/listingPrep.js` fuer die Filter; beide muessen gleich zaehlen.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.photos import own_photos
from app.domain.stock_location import location_label
from app.models.inventory import InventoryItem, InventoryItemType, InventoryStatus
from app.models.listing import OPEN_LISTING_STATUSES, ListingPlatform, ListingStatus
from app.services.ka_handover import missing_parts
from app.services.listing_prepare import draft_price
from app.services.pricing_rules import DEFAULT_RULES, PricingRules, load_rules
from app.services.sales_mode import SalesMode

CANDIDATE_COUNT = 3
_RUNNING = (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value)


# ── Regeln (rein, ohne DB) ──────────────────────────────────────────


def has_photo(item) -> bool:
    return bool(own_photos(item))


def is_running(item) -> bool:
    return any(listing.status in _RUNNING for listing in item.listings)


def is_ready_to_post(item) -> bool:
    """Entwurf mit Preis, Foto und Kiste, noch keine laufende Anzeige."""
    if item.status != InventoryStatus.HOLDING.value or not has_photo(item) or not item.location_box or is_running(item):
        return False
    return any(
        listing.status == ListingStatus.DRAFT.value and (listing.current_price or 0) > 0
        for listing in item.listings
    )


def is_candidate(item) -> bool:
    """Lego im Bestand mit Foto und Kiste, ohne offenes Listing (kein Entwurf, keine Anzeige)."""
    return (
        item.status == InventoryStatus.HOLDING.value
        and item.item_type == InventoryItemType.LEGO.value
        and has_photo(item)
        and bool(item.location_box)
        and not any(listing.status in OPEN_LISTING_STATUSES for listing in item.listings)
    )


@dataclass
class Candidate:
    item_id: int
    set_number: str | None
    set_name: str
    suggested_price: float
    photo_count: int
    location: str | None


def pick_candidates(
    items, limit: int = CANDIDATE_COUNT, rules: PricingRules = DEFAULT_RULES
) -> list[Candidate]:
    """Hoechster Preisvorschlag zuerst: bei gleicher Arbeit bringt der teurere
    Posten mehr (dieselbe Regel wie das Montags-Paket). Ohne Preisvorschlag
    kein Kandidat, "Inserat vorbereiten" braeuchte sonst einen Preis von Hand."""
    priced = []
    for item in items:
        if not is_candidate(item):
            continue
        price = draft_price(item, None, None, rules)
        if price is not None and price > 0:
            priced.append((price, item))
    priced.sort(key=lambda pair: (-pair[0], pair[1].id))
    return [
        Candidate(
            item_id=item.id,
            set_number=item.set_number,
            set_name=item.set_name,
            suggested_price=round(price, 2),
            photo_count=len(own_photos(item)),
            location=location_label(item),
        )
        for price, item in priced[:limit]
    ]


@dataclass
class PostingTask:
    """Aufgabe "Anzeige einstellen" fuer einen Menschen."""

    listing_id: int
    item_id: int
    title: str
    price: float | None
    missing: list[str]  # leer = einstellbereit


def posting_tasks(items, sales_mode: SalesMode = SalesMode.PRIVATE) -> list[PostingTask]:
    """Einstellbereite zuerst, darin der hoechste Preis."""
    tasks = [
        PostingTask(
            listing_id=listing.id,
            item_id=item.id,
            title=listing.title or item.set_name,
            price=listing.current_price,
            missing=missing_parts(listing, item, sales_mode),
        )
        for item in items
        if item.status == InventoryStatus.HOLDING.value and not is_running(item)
        for listing in item.listings
        if listing.platform == ListingPlatform.KLEINANZEIGEN.value and listing.status == ListingStatus.DRAFT.value
    ]
    return sorted(tasks, key=lambda t: (bool(t.missing), -(t.price or 0), t.listing_id))


@dataclass
class SalesCockpit:
    lego_holding: int
    lego_without_photo: int
    without_location: int
    drafts_ready: int
    posting_tasks: list[PostingTask]
    candidates: list[Candidate]


def build_cockpit(items, rules: PricingRules = DEFAULT_RULES) -> SalesCockpit:
    holding = [item for item in items if item.status == InventoryStatus.HOLDING.value]
    lego = [item for item in holding if item.item_type == InventoryItemType.LEGO.value]
    return SalesCockpit(
        lego_holding=len(lego),
        lego_without_photo=sum(1 for item in lego if not has_photo(item)),
        without_location=sum(1 for item in holding if not item.location_box),
        drafts_ready=sum(1 for item in holding if is_ready_to_post(item)),
        posting_tasks=posting_tasks(holding, rules.sales_mode),
        candidates=pick_candidates(holding, rules=rules),
    )


# ── Laden ───────────────────────────────────────────────────────────


async def load_cockpit(session: AsyncSession) -> SalesCockpit:
    items = (
        await session.execute(select(InventoryItem).where(InventoryItem.status == InventoryStatus.HOLDING.value))
    ).scalars().all()
    return build_cockpit(list(items), await load_rules(session))
