"""Inserat vorbereiten: ein Weg vom Inventarposten zum fertigen Entwurf.

Vorher gab es zwei Textwege nebeneinander: `/sell-links` kopierte einen
festen Kurztext ohne Listing, `/listings/draft` liess die KI schreiben. Jetzt
legt `prepare_listing_draft` immer eine DRAFT-Zeile an (oder nimmt die schon
vorhandene) und traegt Text und Preisvorschlag ein. Die feste Vorlage lebt nur
noch als Rueckfall, wenn die KI ausfaellt — dann mit sichtbarer Warnung.

Hier wird nichts eingestellt, nur vorbereitet. Kleinanzeigen stellt ein Mensch
mit dem Uebergabepaket ein (ADR 0002, `app/services/ka_handover.py`).
Kein Import aus den Routen-Modulen, sonst Zirkularimport.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from urllib.parse import urlparse

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai import AIProviderError, ListingText, get_provider
from app.domain.condition import condition_ad_label, condition_ad_title_suffix, condition_value_factor
from app.domain.market_freshness import is_market_price_stale
from app.engine.market_consensus import PriceBasis
from app.models.inventory import InventoryItem, InventoryItemType, InventoryStatus
from app.models.listing import OPEN_LISTING_STATUSES, Listing, ListingPlatform, ListingStatus, PriceType
from app.services.listing_rules import (
    compute_next_check,
    cost_floor,
    default_min_price,
    default_price_type,
    round_price,
    validate_activation,
)
from app.services.official_image import length_problem, sync_image_note
from app.services.pricing_rules import DEFAULT_RULES, PricingRules
from app.services.sales_mode import SalesMode, text_problem, with_sales_note

logger = structlog.get_logger()

TITLE_MAX_LENGTH = Listing.__table__.c.title.type.length
# Laenge, die der alte Kleinanzeigen-/eBay-Kurztext schon benutzte.
TEMPLATE_TITLE_MAX_LENGTH = 80

_LEGO_PREFIX = re.compile(r"^\s*LEGO\s*®?\s*", re.IGNORECASE)


class TextSource(StrEnum):
    AI = "KI"  # frisch von der KI geschrieben
    TEMPLATE = "VORLAGE"  # KI ausgefallen, feste Vorlage
    EXISTING = "ENTWURF"  # vorhandener Entwurfstext (z. B. aus /lego-eingang) uebernommen


class ListingPrepareError(Exception):
    """Fachlicher Grund, warum kein Entwurf entsteht. Die Route macht daraus 400."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass
class PreparedDraft:
    listing: Listing
    created: bool
    text_source: TextSource
    warning: str | None = None


def listing_name(item: InventoryItem) -> str:
    """Artikelname fuer den KI-Prompt. Bei Lego gehoeren Marke und Setnummer in
    den Titel -- danach wird gesucht."""
    if item.item_type != InventoryItemType.LEGO.value or not item.set_number:
        return item.set_name
    if re.search(rf"\b{re.escape(item.set_number)}\b", item.set_name):
        return item.set_name
    return f"LEGO {item.set_number} {_LEGO_PREFIX.sub('', item.set_name)}"


def condition_market_price(item: InventoryItem) -> float | None:
    """Marktpreis der Position, umgerechnet auf ihren Zustand.

    Die Lego-Preisquellen (Konsens, BrickMerge, Analyse-Historie) liefern den
    Preis fuer neue, vollstaendige Ware. Ein gebrauchtes Set bekam deshalb den
    OVP-Preis vorgeschlagen. Der Faktor kommt aus derselben Tabelle wie im
    Deal-Checker (`condition_value_factor`).

    Ausnahme EBAY_SOLD: die manuelle Neubewertung sonstiger Artikel sucht ohne
    Zustand, ihr Median mischt neue und gebrauchte Verkaeufe schon. Ein
    Abschlag darauf zaehlte den Zustand doppelt.
    """
    if item.current_market_price is None:
        return None
    if item.market_price_basis == PriceBasis.EBAY_SOLD:
        return item.current_market_price
    return round(item.current_market_price * condition_value_factor(item.condition), 2)


@dataclass(frozen=True)
class StartPrice:
    """Preisvorschlag fuer eine neue Anzeige und worauf er beruht."""

    price: float
    note: str
    from_sales: bool  # genug Verkaeufe: Preis nach Regel. Sonst nur ein Anhaltspunkt.


def start_price(item: InventoryItem, now: datetime, rules: PricingRules = DEFAULT_RULES) -> StartPrice | None:
    """Startpreis (#48): Median der Verkaeufe minus Sicherheitsabschlag.

    Zaehlt nur erzielte eBay-Verkaufspreise, nie Angebote oder Haendlerpreise.
    Reichen sie nicht, kommt der bisherige Schaetzwert mit dem Vermerk "Zu wenig
    Daten": Marktpreis nach Zustand, Mitte der KI-Spanne oder 1,5-facher
    Einkaufspreis. KI-Spanne und Einkaufspreis gelten schon fuer den Zustand."""
    count = item.sold_sample_size or 0
    stale = count > 0 and is_market_price_stale(item.sold_checked_at, now)
    if item.sold_median_price and count >= rules.min_sample and not stale:
        # Sonstige Artikel werden ohne Zustand gesucht, der Median mischt schon.
        factor = 1.0 if item.item_type == InventoryItemType.GENERIC.value else condition_value_factor(item.condition)
        value = item.sold_median_price * factor
        discount = rules.start_discount_percent
        note = f"Median aus {count} Verkäufen{' nach Zustand' if factor != 1 else ''} minus {discount:g} %"
        price = round_price(value * (1 - discount / 100), value, rules.round_step)
        return StartPrice(price=price, note=note.replace(".", ","), from_sales=True)

    market = condition_market_price(item)
    if market is not None:
        price, basis = market, "Marktpreis"
    elif item.ai_price_min is not None and item.ai_price_max is not None:
        price, basis = (item.ai_price_min + item.ai_price_max) / 2, "KI-Preisspanne"
    elif item.buy_price is not None:
        price, basis = item.buy_price * 1.5, "Einkaufspreis"
    else:
        return None
    if stale and count >= rules.min_sample:
        why = f"Verkaufsdaten veraltet ({count} Verkäufe)"
    else:
        why = f"Zu wenig Daten ({count} von {rules.min_sample} Verkäufen{', veraltet' if stale else ''})"
    note = f"{why}: Schätzung aus {basis}, bitte prüfen"
    return StartPrice(price=round(price, 2), note=note, from_sales=False)


def draft_price(
    item: InventoryItem,
    listing: Listing | None,
    body_price: float | None,
    rules: PricingRules = DEFAULT_RULES,
) -> float | None:
    """Preis-Fallback-Kette fuer Entwuerfe und Text-Refresh.

    Reihenfolge: expliziter Preis aus dem Request-Body, dann der laufende
    Anzeigenpreis eines schon eingestellten Listings (ACTIVE/PAUSED — beim
    Text-Refresh gibt es keinen Body-Preis), dann `start_price`.
    None, wenn keine Quelle greift.
    """
    if body_price is not None:
        return body_price
    if listing is not None and listing.status in (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value):
        return listing.current_price
    proposal = start_price(item, datetime.now(UTC), rules)
    return proposal.price if proposal is not None else None


def stale_market_warning(item: InventoryItem, now: datetime) -> str | None:
    """Hinweis, wenn der Preisvorschlag auf einem veralteten Marktwert beruht.

    Nur fuer den Fall, dass `start_price` tatsaechlich beim Marktwert landet;
    der Aufrufer prueft, dass weder Body-, Listing- noch Verkaufspreise greifen.
    """
    if condition_market_price(item) is None:
        return None
    if not is_market_price_stale(item.market_price_updated_at, now):
        return None
    updated_at = item.market_price_updated_at
    since = f"vom {updated_at:%d.%m.%Y} " if updated_at else ""
    return f"Preisvorschlag beruht auf einem veralteten Marktwert {since}— bitte Preis prüfen"


def template_listing_text(item: InventoryItem, *, price: float, price_type: str) -> ListingText:
    """Feste Vorlage, wenn die KI nicht schreibt. Behauptet nur, was in der
    Zeile steht: der Zustand kommt aus `item.condition`, nie fest verdrahtet."""
    title = listing_name(item) if item.set_number else item.set_name
    suffix = condition_ad_title_suffix(item.condition)
    if suffix:
        title = f"{title} {suffix}"
    if len(title) > TEMPLATE_TITLE_MAX_LENGTH:
        title = title[: TEMPLATE_TITLE_MAX_LENGTH - 3] + "..."

    lines = [f"LEGO Set {item.set_number} - {item.set_name}" if item.set_number else item.set_name]
    ad_label = condition_ad_label(item.condition)
    if ad_label:
        lines.append(f"Zustand: {ad_label}")
    price_suffix = " VB" if price_type == PriceType.VB.value else ""
    lines.append(f"Preis: {price:.0f}€{price_suffix}")
    if (item.quantity or 1) > 1:
        lines.append(f"{item.quantity} Stück vorhanden, der Preis gilt pro Stück.")
    body = "\n".join(lines) + "\n\nVersand möglich."
    return ListingText(title=title, body=body, platform_category="")


def open_listing_for(item: InventoryItem, platform: str) -> Listing | None:
    return next((x for x in item.listings if x.platform == platform and x.status in OPEN_LISTING_STATUSES), None)


def normalize_platform(platform: str) -> str:
    value = (platform or "").strip().upper()
    if value not in (p.value for p in ListingPlatform):
        raise ListingPrepareError(f"Unbekannte Plattform: {value}")
    return value


def check_item_can_be_listed(item: InventoryItem) -> None:
    if item.status == InventoryStatus.SOLD.value:
        raise ListingPrepareError("Verkaufte Artikel lassen sich nicht neu einstellen")
    if item.status == InventoryStatus.DRAFT.value:
        raise ListingPrepareError("Entwurf zuerst bestaetigen")
    # Gilt nur fuer neue Listings: laufende Anzeigen kommen hier nicht vorbei.
    if not item.sku:
        raise ListingPrepareError("SKU fehlt — Posten einmal bearbeiten und speichern")
    if not item.location_box:
        raise ListingPrepareError("Lagerort fehlt — bitte zuerst die Kiste am Posten eintragen")


async def write_text(
    item: InventoryItem, *, platform: str, price: float, price_type: str, sales_mode: SalesMode = SalesMode.PRIVATE
) -> ListingText:
    """Nur die KI. Fehler gehen als AIProviderError an den Aufrufer."""
    provider = get_provider()
    return await provider.write_listing(
        name=listing_name(item),
        condition=item.condition,
        notes=item.notes,
        platform=platform,
        price=price,
        price_type=price_type,
        quantity=item.quantity,
        sales_mode=sales_mode,
    )


def apply_text(
    listing: Listing, item: InventoryItem, text: ListingText, sales_mode: SalesMode = SalesMode.PRIVATE
) -> None:
    """Neuen Text samt Baustein zum Verkaufsmodus und Bildhinweis eintragen."""
    listing.title = text.title[:TITLE_MAX_LENGTH]
    listing.body = with_sales_note(text.body, sales_mode)
    listing.platform_category = text.platform_category or None
    sync_image_note(listing, item)


async def switch_drafts(session: AsyncSession, mode: SalesMode) -> int:
    """Texte aller Entwuerfe auf den neuen Verkaufsmodus umstellen. Committet nicht.

    Laufende Anzeigen bleiben, wie sie auf der Plattform stehen."""
    rows = await session.execute(
        select(Listing)
        .where(Listing.status == ListingStatus.DRAFT.value, Listing.body.is_not(None))
        .options(selectinload(Listing.item).selectinload(InventoryItem.photos))
    )
    changed = 0
    for listing in rows.scalars():
        before = listing.body
        listing.body = with_sales_note(before, mode)
        sync_image_note(listing, listing.item)
        changed += listing.body != before
    return changed


async def prepare_listing_draft(
    item: InventoryItem, platform: str, *, price: float | None = None, rules: PricingRules = DEFAULT_RULES
) -> PreparedDraft:
    """Legt den Entwurf an oder frischt den vorhandenen auf. Committet nicht.

    - Offenes ACTIVE/PAUSED-Listing auf der Plattform: Fehler, die Anzeige
      laeuft schon.
    - Vorhandener DRAFT mit Text: Text bleibt (kein bezahlter KI-Aufruf),
      nur der Preis wird gesetzt, falls er fehlt oder ausdruecklich kommt.
    - Sonst schreibt die KI; faellt sie aus, greift die Vorlage mit Warnung.
    """
    check_item_can_be_listed(item)
    platform = normalize_platform(platform)
    existing = open_listing_for(item, platform)
    if existing is not None and existing.status != ListingStatus.DRAFT.value:
        raise ListingPrepareError("Auf dieser Plattform läuft schon eine Anzeige")

    if price is not None and price <= 0:
        raise ListingPrepareError("Preis muss groesser 0 sein")
    existing_price = existing.current_price if existing is not None else None
    now = datetime.now(UTC)
    proposal = start_price(item, now, rules) if price is None and not existing_price else None
    resolved_price = price or existing_price or (proposal.price if proposal else None)
    if resolved_price is None:
        raise ListingPrepareError("Kein Preis ermittelbar — bitte Preis angeben")
    price_warning = None
    if proposal is not None and not proposal.from_sales:
        price_warning = " · ".join(filter(None, (proposal.note, stale_market_warning(item, now))))
    resolved_price = round(resolved_price, 2)

    created = existing is None
    if existing is not None:
        listing = existing
    else:
        listing = Listing(
            item_id=item.id,
            platform=platform,
            status=ListingStatus.DRAFT.value,
            price_type=default_price_type(platform),
            check_interval_days=rules.first_drop_days,
            price_drop_percent=rules.drop_percent,
        )
    listing.current_price = resolved_price
    if proposal is not None:
        listing.price_note = proposal.note
    elif price is not None:
        listing.price_note = None  # Preis von Hand

    # Der Preis steht im Text. Kommt ein anderer Preis, waere der alte Text falsch.
    price_unchanged = existing_price is None or existing_price == resolved_price
    if listing.title and listing.body and price_unchanged:
        problem = text_problem(listing.body, rules.sales_mode)
        if problem:  # z. B. importiert, waehrend schon der andere Modus galt
            listing.body = with_sales_note(listing.body, rules.sales_mode)
            problem = text_problem(listing.body, rules.sales_mode)
        sync_image_note(listing, item)
        return PreparedDraft(
            listing=listing,
            created=created,
            text_source=TextSource.EXISTING,
            warning=" · ".join(filter(None, (price_warning, problem, length_problem(listing, item)))) or None,
        )

    warning = None
    try:
        text = await write_text(
            item,
            platform=platform,
            price=resolved_price,
            price_type=listing.price_type,
            sales_mode=rules.sales_mode,
        )
        source = TextSource.AI
    except AIProviderError as exc:
        logger.warning("listing.prepare_ai_fallback", item_id=item.id, platform=platform, error=exc.detail)
        text = template_listing_text(item, price=resolved_price, price_type=listing.price_type)
        source = TextSource.TEMPLATE
        warning = f"KI-Text nicht verfügbar ({exc.detail}) — Vorlagentext verwendet"
    apply_text(listing, item, text, rules.sales_mode)
    problems = (text_problem(listing.body, rules.sales_mode), length_problem(listing, item))
    warning = " · ".join(filter(None, (price_warning, warning, *problems))) or None
    return PreparedDraft(listing=listing, created=created, text_source=source, warning=warning)


_PLATFORM_HOSTS = {
    ListingPlatform.KLEINANZEIGEN.value: ("kleinanzeigen.de",),
    ListingPlatform.EBAY.value: ("ebay.de", "ebay.com"),
}


def validate_listing_url(url: str, platform: str) -> str | None:
    """Fehlertext, wenn die eingefuegte URL nicht zur Plattform passt, sonst None.

    Faengt den haeufigsten Fehlgriff ab: Zwischenablage enthaelt noch den
    Anzeigentext statt der Adresse, oder die Adresse der anderen Plattform."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "Bitte die vollständige Adresse der Anzeige einfügen (https://…)"
    host = parsed.hostname.lower()
    allowed = _PLATFORM_HOSTS.get(platform, ())
    if not any(host == domain or host.endswith(f".{domain}") for domain in allowed):
        return f"Die Adresse gehört nicht zu {platform.title()} ({host})"
    return None


def activate_draft(
    listing: Listing,
    item: InventoryItem,
    *,
    url: str,
    price: float | None = None,
    min_price: float | None = None,
    listed_at: date | None = None,
    shipping_cost: float | None = None,
    rules: PricingRules = DEFAULT_RULES,
) -> None:
    """Entwurf -> aktiv, sobald die Anzeige steht. Committet nicht.

    Gemeinsamer Weg fuer "Adresse einfuegen" in der App und fuer das Einstellen
    ueber die eBay-API: Preis kommt vom Entwurf (ausser er wird mitgegeben),
    Datum ist heute, Schmerzgrenze die Kosten-Untergrenze mit `shipping_cost`
    (`shipping_cost_for`), leer nach `default_min_price`."""
    if listing.status != ListingStatus.DRAFT.value:
        raise ListingPrepareError("Nur ein Entwurf laesst sich aktiv schalten")
    check_item_can_be_listed(item)

    url = url.strip()
    url_error = validate_listing_url(url, listing.platform)
    if url_error:
        raise ListingPrepareError(url_error)
    resolved_price = price if price is not None else listing.current_price
    if resolved_price is None:
        raise ListingPrepareError("Der Entwurf hat keinen Preis — bitte Preis angeben")
    resolved_min = min_price
    if resolved_min is None:
        resolved_min = default_min_price(resolved_price, cost_floor(item, listing.platform, shipping_cost, rules))
    error = validate_activation(listing.platform, resolved_price, resolved_min)
    if error:
        raise ListingPrepareError(error)

    resolved_date = listed_at or date.today()
    listing.status = ListingStatus.ACTIVE.value
    listing.url = url
    listing.current_price = resolved_price
    listing.price_note = None  # mit dem Einstellen bestaetigt
    listing.min_price = resolved_min
    listing.listed_at = resolved_date
    listing.next_check_at = compute_next_check(resolved_date, listing.check_interval_days)
