"""Lego-Set aus dem Inventar per eBay Sell API einstellen, beenden, abgleichen.

Nachtrag ADR 0002 (Entscheidung Sebastian 25.10.2026, „alles wie es am
einfachsten ist“). Ablauf beim Einstellen eines eBay-Entwurfs:

1. Fotos zur Media API (EPS-Adressen; unsere Fotos sind nicht oeffentlich),
2. `createOrReplaceInventoryItem` mit Titel, Text, Zustand, Fotos, Menge,
3. Angebot anlegen oder aktualisieren (`createOffer`/`updateOffer`),
   Festpreis aus dem Entwurf (Zustandsabschlag steckt schon in
   `draft_price`), Geschaeftsrichtlinien, Lagerort,
4. `publishOffer` -> Listing ACTIVE mit Artikel-URL; Schmerzgrenze ist die
   Kosten-Untergrenze.

Danach: Preisvorschlag uebernehmen schiebt ihn zu eBay
(`push_price`), Beenden zieht das Angebot zurueck und gleicht dessen
Bestellungen ab (`end_and_sync`), und der Verkaufsabgleich (`sync_sales`,
Celery) markiert auf eBay Verkauftes im Inventar und meldet offene Anzeigen
auf anderen Kanaelen.

Eingestellt, geaendert und beendet wird nur auf Sebastians Klick (App) oder
Befehl, nie automatisch, und nur mit `EBAY_DRY_RUN=false`. Im Testmodus enden
diese Ablaeufe ohne Netz mit `EbayDryRunError` (samt den gebauten Daten).
Der Service committet nicht.
"""

from __future__ import annotations

import html
import json
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import structlog
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.domain.condition import normalize_condition
from app.domain.photos import own_photos
from app.engine.roi_calculator import calculate_realized_sale
from app.models.inventory import InventoryItem, InventoryItemType, InventoryStatus
from app.models.listing import OPEN_LISTING_STATUSES, Listing, ListingPlatform, ListingStatus
from app.models.listing_posting_job import ListingPostingJob, PostingJobStatus
from app.models.settings import AppSetting
from app.services.ebay_api import EbayClient, EbayError, EbayInputError
from app.services.listing_prepare import ListingPrepareError, activate_draft, check_item_can_be_listed
from app.services.official_image import sync_image_note
from app.services.picking import pick_text, request_pick
from app.services.pricing_rules import DEFAULT_RULES, PricingRules
from app.services.sales_mode import SalesMode, text_problem

logger = structlog.get_logger()

# Auf eBay kaeuflich; nur so lange darf der Abgleich buchen.
_LIVE_STATUSES = (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value)

# "Each listing can be revised up to 250 times in one calendar day" (Inventory
# API, updateOffer/bulkUpdatePriceQuantity, abgerufen 25.12.2026). Welche Zeitzone
# der Kalendertag hat, sagt eBay nicht; 250 in 24 Stunden haelt ihn in jeder ein.
EBAY_MAX_REVISIONS_PER_DAY = 250

EBAY_TITLE_MAX = 80
EBAY_MAX_PHOTOS = 10  # export_photos liefert hoechstens so viele; eBay nimmt bis 24

# Inventory-API-ConditionEnum. LEGO-Komplettsets (19006) kennen Neu (1000),
# Neu: Sonstige (1500) und Gebraucht (3000 = USED_EXCELLENT). Unvollstaendige
# Sets laufen als Gebraucht mit Zustandsbeschreibung.
_EBAY_CONDITION = {
    "NEW_SEALED": ("NEW", None),
    "NEW_OPEN_BOX": ("NEW_OTHER", "Neu, Verpackung geöffnet."),
    "USED_COMPLETE": ("USED_EXCELLENT", "Gebraucht, vollständig."),
    "USED_INCOMPLETE": ("USED_EXCELLENT", "Gebraucht, nicht vollständig — Details siehe Beschreibung."),
}


class EbayLimitError(EbayError):
    """Tageslimit von eBay erreicht. Nichts ging raus."""


# ── reine Regeln ────────────────────────────────────────────────────


def ebay_sku(item_sku: str, listing_id: int, environment: str) -> str:
    """Interne SKU plus Umgebung und Listing, z. B. `L-0042-P-17`.

    Eindeutig je Listing: eine Bestellung zum frueheren Angebot desselben Postens
    darf nicht beim neuen landen. Sandbox und Produktion kollidieren nie."""
    env = "P" if environment == "production" else "S"
    return f"{item_sku}-{env}-{listing_id}"


def ebay_title(title: str) -> str:
    title = " ".join((title or "").split())
    if len(title) <= EBAY_TITLE_MAX:
        return title
    cut = title[:EBAY_TITLE_MAX]
    space = cut.rfind(" ")
    if space >= EBAY_TITLE_MAX // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-")


def ebay_condition(condition: str | None) -> tuple[str, str | None]:
    key = normalize_condition(condition)
    if key not in _EBAY_CONDITION:
        raise EbayInputError("Zustand unbekannt — bitte am Posten setzen, bevor er auf eBay geht")
    return _EBAY_CONDITION[key]


def description_html(body: str) -> str:
    """Anzeigentext als schlichtes HTML: escapen, Absaetze und Zeilen erhalten."""
    paragraphs = [p.strip() for p in (body or "").strip().split("\n\n") if p.strip()]
    return "".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paragraphs)


def check_publishable(
    listing: Listing, item: InventoryItem, sales_mode: SalesMode = SalesMode.PRIVATE
) -> None:
    if listing.platform != ListingPlatform.EBAY.value:
        raise EbayInputError("Nur eBay-Entwürfe lassen sich über die eBay-API einstellen")
    if listing.status != ListingStatus.DRAFT.value:
        raise EbayInputError("Nur ein Entwurf lässt sich einstellen")
    try:
        check_item_can_be_listed(item)
    except ListingPrepareError as exc:
        raise EbayInputError(exc.detail) from exc
    if item.item_type != InventoryItemType.LEGO.value or not item.set_number:
        raise EbayInputError("Über die eBay-API werden vorerst nur Lego-Sets mit Setnummer eingestellt")
    if not (listing.title or "").strip() or not (listing.body or "").strip():
        raise EbayInputError("Der Entwurf braucht Titel und Text")
    problem = text_problem(listing.body, sales_mode)
    if problem:
        raise EbayInputError(problem)
    if not listing.current_price or listing.current_price <= 0:
        raise EbayInputError("Der Entwurf braucht einen Preis")
    if not own_photos(item):
        raise EbayInputError("eBay verlangt mindestens ein Foto")
    ebay_condition(item.condition)


def build_inventory_item(item: InventoryItem, listing: Listing, image_urls: list[str]) -> dict:
    condition, condition_text = ebay_condition(item.condition)
    aspects = {"Marke": ["LEGO"], "Produktart": ["Komplettset"], "LEGO Set-Nummer": [item.set_number]}
    if item.theme:
        aspects["LEGO Themenwelt"] = [item.theme]
    body: dict = {
        "product": {
            "title": ebay_title(listing.title),
            "description": description_html(listing.body),
            "brand": "LEGO",
            "mpn": item.set_number,
            "aspects": aspects,
            "imageUrls": image_urls,
        },
        "condition": condition,
        "availability": {"shipToLocationAvailability": {"quantity": max(1, item.quantity or 1)}},
    }
    if condition_text:
        body["conditionDescription"] = condition_text
    return body


@dataclass(frozen=True)
class PolicyIds:
    fulfillment: str
    payment: str
    returns: str


def build_offer(item: InventoryItem, listing: Listing, sku: str, policies: PolicyIds) -> dict:
    return {
        "sku": sku,
        "marketplaceId": settings.ebay_marketplace_id,
        "format": "FIXED_PRICE",
        "availableQuantity": max(1, item.quantity or 1),
        "categoryId": settings.ebay_lego_category_id,
        "listingDescription": description_html(listing.body),
        "listingDuration": "GTC",
        "merchantLocationKey": settings.ebay_location_key,
        "pricingSummary": {"price": {"value": f"{listing.current_price:.2f}", "currency": "EUR"}},
        "listingPolicies": {
            "fulfillmentPolicyId": policies.fulfillment,
            "paymentPolicyId": policies.payment,
            "returnPolicyId": policies.returns,
        },
    }


# ── Richtlinien ─────────────────────────────────────────────────────


def commercial_return_policy_name() -> str:
    return f"{settings.ebay_policy_name} gewerblich"


async def resolve_policies(client: EbayClient, sales_mode: SalesMode = SalesMode.PRIVATE) -> PolicyIds:
    """IDs aus der .env, sonst die Richtlinie namens `ebay_policy_name`, sonst
    die einzige vorhandene. Mehrdeutig oder keine: klare Fehlermeldung.

    Gewerblich zaehlt fuer die Ruecknahme nur die Richtlinie mit eigenem Namen: Die
    private schliesst Ruecknahme aus, und ihre ID kann noch in der .env stehen."""
    configured = {
        "fulfillment": settings.ebay_fulfillment_policy_id,
        "payment": settings.ebay_payment_policy_id,
        "return": settings.ebay_return_policy_id,
    }
    resolved: dict[str, str] = {}
    for kind, value in configured.items():
        if kind == "return" and sales_mode is SalesMode.COMMERCIAL:
            name = commercial_return_policy_name()
            found = [p for p in await client.list_policies(kind) if p.get("name") == name]
            if not found:
                raise EbayError(
                    f"Verkaufsmodus gewerblich: In eBay fehlt eine Rücknahme-Richtlinie namens „{name}“. "
                    "Die Bedingungen legst du dort selbst fest"
                )
            resolved[kind] = str(found[0]["returnPolicyId"])
            continue
        if value:
            resolved[kind] = value
            continue
        policies = await client.list_policies(kind)
        named = [p for p in policies if p.get("name") == settings.ebay_policy_name]
        candidates = named or (policies if len(policies) == 1 else [])
        if len(candidates) != 1:
            raise EbayError(
                f"eBay-{kind}-Richtlinie nicht eindeutig ({len(policies)} vorhanden) — "
                f"`python -m app.tools.ebay_setup policies` ausführen oder ID in der .env setzen"
            )
        resolved[kind] = str(candidates[0][f"{kind}PolicyId"])
    return PolicyIds(fulfillment=resolved["fulfillment"], payment=resolved["payment"], returns=resolved["return"])


def _planned_policies(sales_mode: SalesMode) -> PolicyIds:
    """Fuer den Testmodus: ohne Nachfrage bei eBay, Platzhalter statt gesuchter IDs."""
    found_by_name = f"<Richtlinie „{settings.ebay_policy_name}“>"
    return PolicyIds(
        fulfillment=settings.ebay_fulfillment_policy_id or found_by_name,
        payment=settings.ebay_payment_policy_id or found_by_name,
        returns=f"<Richtlinie „{commercial_return_policy_name()}“>"
        if sales_mode is SalesMode.COMMERCIAL
        else settings.ebay_return_policy_id or found_by_name,
    )


# ── Einstellen, Preis, Beenden ──────────────────────────────────────


async def upload_photos(client: EbayClient, item: InventoryItem, photo_root: Path) -> list[str]:
    # Gleiche Aufbereitung wie fuer Kleinanzeigen: verkleinert, ohne EXIF (Aufnahmeort).
    from app.services.ka_posting import export_photos

    with tempfile.TemporaryDirectory(prefix="ebay-photos-") as tmp:
        target = Path(tmp) / "photos"
        paths = export_photos(item, photo_root, target, platform=ListingPlatform.EBAY.value)[:EBAY_MAX_PHOTOS]
        if not paths:
            raise EbayError("Keine Fotodatei gefunden — Fotos am Posten prüfen")
        if client.config.dry_run:
            return [f"<Foto {path.name}>" for path in paths]
        return [await client.upload_image(path.read_bytes(), path.name) for path in paths]


async def publish_listing(
    listing: Listing,
    item: InventoryItem,
    client: EbayClient,
    *,
    photo_root: Path,
    today: date | None = None,
    shipping_cost: float | None = None,
    rules: PricingRules = DEFAULT_RULES,
) -> str:
    """eBay-Entwurf einstellen. Gibt die Artikel-URL zurueck.

    Setzt SKU und Angebots-ID, sobald sie feststehen: scheitert ein spaeterer
    Schritt, speichert die Route sie trotzdem, und der naechste Versuch nimmt
    dasselbe Angebot statt ein zweites anzulegen."""
    mode = rules.sales_mode
    check_publishable(listing, item, mode)
    client.require_confirmation("Einstellen")
    policies = _planned_policies(mode) if client.config.dry_run else await resolve_policies(client, mode)
    image_urls = await upload_photos(client, item, photo_root)
    before = listing.body, listing.ebay_sku
    # Der Zustand kann sich seit dem Entwurf geaendert haben, und mit ihm die Bildauswahl.
    sync_image_note(listing, item)
    if not listing.ebay_sku:
        listing.ebay_sku = ebay_sku(item.sku, listing.id, client.config.environment)
    sku = listing.ebay_sku

    inventory_item = build_inventory_item(item, listing, image_urls)
    offer = build_offer(item, listing, sku, policies)
    if client.config.dry_run:
        listing.body, listing.ebay_sku = before  # der Entwurf bleibt, wie er war
    client.guard_write("Einstellen", {"sku": sku, "inventory_item": inventory_item, "offer": offer})

    await client.put_inventory_item(sku, inventory_item)
    offer_id = listing.ebay_offer_id or await client.find_offer_id(sku)
    ebay_item_id = None
    if offer_id:
        await client.update_offer(offer_id, offer)
        # Ein frueherer Versuch kann veroeffentlicht haben, ohne dass die App es
        # erfuhr (Timeout). Dann die vorhandene Artikelnummer uebernehmen.
        existing = await client.get_offer(offer_id) or {}
        if existing.get("status") == "PUBLISHED":
            ebay_item_id = str((existing.get("listing") or {}).get("listingId") or "") or None
    else:
        offer_id = await client.create_offer(offer)
    listing.ebay_offer_id = offer_id

    if ebay_item_id is None:
        ebay_item_id = await client.publish_offer(offer_id)
    url = client.item_url(ebay_item_id)
    listing.ebay_listing_id = ebay_item_id
    try:
        activate_draft(listing, item, url=url, listed_at=today, shipping_cost=shipping_cost, rules=rules)
    except ListingPrepareError as exc:  # pragma: no cover - check_publishable deckt das vorher ab
        raise EbayError(exc.detail) from exc
    logger.info("ebay.published", item_id=item.id, listing_id=listing.id, ebay_item_id=ebay_item_id)
    return url


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # SQLite liefert ohne Zeitzone


def is_api_listing(listing: Listing) -> bool:
    return listing.platform == ListingPlatform.EBAY.value and bool(listing.ebay_offer_id and listing.ebay_sku)


async def push_price(listing: Listing, item: InventoryItem, new_price: float, client: EbayClient) -> None:
    """Neuen Preis eines aktiven API-Listings auf eBay setzen (vor dem Commit)."""
    if not is_api_listing(listing) or listing.status != ListingStatus.ACTIVE.value:
        return
    # Jede uebernommene Aenderung steht als ListingPriceChange in der Historie.
    since = datetime.now(UTC) - timedelta(days=1)
    recent = sum(1 for change in listing.price_changes if _as_utc(change.changed_at) >= since)
    if recent >= EBAY_MAX_REVISIONS_PER_DAY:
        raise EbayLimitError(
            f"eBay erlaubt höchstens {EBAY_MAX_REVISIONS_PER_DAY} Änderungen pro Angebot und Tag — morgen wieder"
        )
    await client.update_price(sku=listing.ebay_sku, offer_id=listing.ebay_offer_id, price=new_price)
    logger.info("ebay.price_pushed", listing_id=listing.id, price=new_price)


async def _withdraw(listing: Listing, client: EbayClient) -> None:
    if not is_api_listing(listing):
        raise EbayError("Dieses Listing wurde nicht über die eBay-API eingestellt")
    if listing.status not in _LIVE_STATUSES:
        raise EbayError("Nur aktive eBay-Angebote lassen sich beenden")
    client.guard_write("Beenden", {"sku": listing.ebay_sku, "offerId": listing.ebay_offer_id})
    offer = await client.get_offer(listing.ebay_offer_id)
    if offer is not None and offer.get("status") == "PUBLISHED":
        await client.withdraw_offer(listing.ebay_offer_id)
        logger.info("ebay.withdrawn", listing_id=listing.id)
    else:
        # Schon beendet (ausverkauft, abgelaufen, in eBay von Hand): nur nachziehen.
        logger.info("ebay.already_ended", listing_id=listing.id)


async def end_and_sync(session: AsyncSession, listing: Listing, client: EbayClient) -> SyncResult:
    """„Beenden“ von Hand: zurueckziehen, Bestellungen abgleichen, erst dann schliessen (#71).

    Eine Bestellung seit dem letzten Abgleich ginge sonst verloren. Die Reihenfolge
    zaehlt: Nach dem Zurueckziehen kommt keine Bestellung mehr dazu, und solange das
    Listing offen ist, bucht der Abgleich nach seinen normalen Regeln. Lassen sich die
    Bestellungen nicht abfragen, bleibt es offen. Teilen und Loeschen sind dann weiter
    gesperrt, und der naechste Abgleich oder ein zweiter Klick holt es nach."""
    await _withdraw(listing, client)
    # Hat der Celery-Lauf den Verkauf in diesem Moment gebucht, bleibt es dabei (sonst stuende hier noch ACTIVE).
    await session.refresh(listing)
    try:
        result = await sync_sales(session, client, only=listing)
    except EbayError as exc:
        raise EbayError(
            "Das Angebot ist auf eBay beendet, aber seine Bestellungen ließen sich nicht abfragen "
            f"({exc.detail}) — bitte noch einmal beenden"
        ) from exc
    if listing.status in _LIVE_STATUSES:
        listing.status = ListingStatus.ENDED.value
    return result


# ── Verkaufsabgleich ────────────────────────────────────────────────


@dataclass
class SaleNotice:
    item_label: str
    price: float
    open_elsewhere: list[tuple[str, str | None]]  # (Plattform, URL)
    posting_running: bool = False  # Kleinanzeigen-Agent stellt gerade ein
    pick: str = ""  # Pickzeile: SKU, Set, Kiste/Fach


@dataclass
class SyncResult:
    orders_seen: int = 0
    sold: list[SaleNotice] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)  # Teilverkaeufe, von Hand aufteilen
    double_sales: list[str] = field(default_factory=list)  # schon anderswo verkauft, trotzdem eBay-Bestellung
    after_end: list[str] = field(default_factory=list)  # Bestellung erst nach dem Beenden sichtbar, von Hand buchen
    still_running: list[str] = field(default_factory=list)  # anderswo verkauft, eBay-Angebot laeuft noch


# Schon gemeldete Teilverkaeufe (SKU + Bestellnummern), damit Telegram nicht
# alle 30 Minuten dasselbe meldet. Eine neue Bestellung zum selben Posten
# ergibt einen neuen Schluessel und damit eine neue Meldung.
SETTING_REPORTED_PARTIALS = "ebay_reported_partials"
_REPORTED_KEEP = 200


async def _reported_partials(session: AsyncSession) -> tuple[AppSetting | None, list[str]]:
    query = select(AppSetting).where(AppSetting.key == SETTING_REPORTED_PARTIALS)
    row = (await session.execute(query)).scalar_one_or_none()
    try:
        keys = json.loads(row.value) if row and row.value else []
    except ValueError:
        keys = []
    return row, keys if isinstance(keys, list) else []


def _reported_orders(keys: list[str], sku: str) -> set[str]:
    """Bestellnummern, die zu dieser SKU schon gemeldet sind."""
    parts = [key.split("|") for key in keys]  # "SKU|Nr,Nr", "double|SKU|Nr,Nr" oder "running|SKU|"
    return {number for *_, key_sku, numbers in parts if key_sku == sku for number in numbers.split(",")}


def order_cancelled(order: dict) -> bool:
    state = (order.get("cancelStatus") or {}).get("cancelState")
    return state in ("CANCELED", "IN_PROGRESS")


def _amount(value: dict | None) -> float | None:
    try:
        return float((value or {}).get("value"))
    except (TypeError, ValueError):
        return None


def _order_date(order: dict) -> date:
    raw = order.get("creationDate") or ""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        return date.today()


def apply_ebay_sale(
    item: InventoryItem, listing: Listing, price: float, sold_on: date, quantity: int
) -> list[Listing]:
    """Posten und eBay-Listing als verkauft markieren, wie „Verkauft“ in der App.

    `price` ist der Gesamterloes aller zugehoerigen Bestellungen, `quantity` die
    dabei verkaufte Stueckzahl (Kaufkosten gelten pro Stueck). Sie wird zur Menge
    des Postens, damit die Historie dieselbe Stueckzahl zeigt, mit der der Gewinn
    gerechnet ist. Anders als die
    App-Route legt der Abgleich (noch) kein DealFeedback an. Gibt die offenen
    Listings auf anderen Kanaelen zurueck (Loesch-Checkliste)."""
    item.status = InventoryStatus.SOLD.value
    item.quantity = quantity
    item.sell_price = round(price, 2)
    item.sell_date = sold_on
    item.sell_platform = "eBay"
    item.sell_signal_active = False
    request_pick(item)
    listing.status = ListingStatus.SOLD.value
    if item.buy_price is not None:
        sale = calculate_realized_sale(price, item.buy_price, item.buy_shipping, quantity)
        item.realized_profit = sale.profit
        item.realized_roi_percent = sale.roi_percent
    return [x for x in item.listings if x is not listing and x.status in OPEN_LISTING_STATUSES]


async def _cancel_open_posting_jobs(session: AsyncSession, listing_ids: list[int], now: datetime) -> bool:
    """Wartende Kleinanzeigen-Auftraege abbrechen. True, wenn einer gerade laeuft:
    den kann nur der Agent beenden, also muss Sebastian die Anzeige pruefen."""
    if not listing_ids:
        return False
    rows = await session.execute(
        select(ListingPostingJob).where(
            ListingPostingJob.listing_id.in_(listing_ids),
            ListingPostingJob.status.in_(
                (PostingJobStatus.REQUESTED.value, PostingJobStatus.APPROVED.value, PostingJobStatus.IN_PROGRESS.value)
            ),
        )
    )
    running = False
    for job in rows.scalars():
        if job.status == PostingJobStatus.IN_PROGRESS.value:
            running = True
            continue
        job.status = PostingJobStatus.CANCELLED.value
        job.finished_at = now
        job.error = "Auf eBay verkauft"
    return running


def _label(item: InventoryItem) -> str:
    return f"{item.set_number} {item.set_name}" if item.set_number else item.set_name


def _after_end_hint(item: InventoryItem) -> str:
    if item.status != InventoryStatus.SOLD.value:
        return "noch im Bestand, Verkauf bitte in der App eintragen"
    sold_via = item.sell_platform or "ohne Plattform"
    return f"schon als verkauft eingetragen ({sold_via}). Ist das ein anderer Verkauf, eBay-Käufer kontaktieren"


def orders_since(listings: Iterable[Listing], now: datetime) -> str:
    """Ab wann getOrders Bestellungen zu diesen Listings liefern soll.

    Ab dem fruehesten Einstell-Datum, damit auch alte Teilverkaeufe zaehlen;
    mindestens das Standardfenster, hoechstens zwei Jahre (Grenze von getOrders)."""
    since = now - timedelta(days=settings.ebay_order_lookback_days)
    listed = [x.listed_at for x in listings if x.listed_at]
    if listed:
        earliest = datetime(min(listed).year, min(listed).month, min(listed).day, tzinfo=UTC) - timedelta(days=1)
        since = max(min(since, earliest), now - timedelta(days=720))
    return since.strftime("%Y-%m-%dT%H:%M:%S.000Z")


async def sync_sales(
    session: AsyncSession, client: EbayClient, now: datetime | None = None, *, only: Listing | None = None
) -> SyncResult:
    """Bestellungen der letzten Tage gegen die API-Listings abgleichen.

    Idempotent: gebucht wird nur auf Listings, die noch ACTIVE/PAUSED sind.
    Beendete bleiben fuer das Standardfenster dabei, aber nur zum Melden: eBay
    zeigt Bestellungen mit Verzoegerung, und nach dem Beenden kann der Posten
    geteilt, geaendert oder anders verkauft sein (#71).

    Liest bei eBay nur. Ist ein Posten anderswo verkauft (Status SOLD), aber sein
    eBay-Angebot laeuft noch, meldet der Abgleich das einmal; zurueckziehen kann es
    nur Sebastian, weil jeder Schreibzugriff seine Bestaetigung braucht (#49).

    `only` beschraenkt den Lauf auf ein Listing."""
    now = now or datetime.now(UTC)
    result = SyncResult()
    since_dt = now - timedelta(days=settings.ebay_order_lookback_days)
    query = (
        select(Listing)
        .where(
            Listing.platform == ListingPlatform.EBAY.value,
            Listing.ebay_sku.is_not(None),
            or_(
                Listing.status.in_(_LIVE_STATUSES),
                # Beendete Zeilen aendert die App nicht mehr, updated_at ist also das Ende.
                and_(Listing.status == ListingStatus.ENDED.value, Listing.updated_at >= since_dt),
            ),
        )
        # Kette ausschreiben: Trotz lazy="selectin" bleibt der Rueckweg item.listings
        # sonst ungeladen, und der Zugriff darauf wirft MissingGreenlet (#70).
        .options(selectinload(Listing.item).selectinload(InventoryItem.listings))
    )
    if only is not None:
        query = query.where(Listing.id == only.id)
    by_sku = {listing.ebay_sku: listing for listing in (await session.execute(query)).scalars()}
    if not by_sku:
        return result

    orders = await client.orders_modified_since(orders_since(by_sku.values(), now))
    result.orders_seen = len(orders)
    sold_qty: dict[str, int] = {}
    order_ids: dict[str, set[str]] = {}
    revenue: dict[str, float] = {}
    last_sale: dict[str, date] = {}
    for order in orders:
        if order_cancelled(order):
            continue
        for line in order.get("lineItems") or []:
            sku = line.get("sku")
            if sku not in by_sku:
                continue
            qty = int(line.get("quantity") or 1)
            sold_qty[sku] = sold_qty.get(sku, 0) + qty
            order_ids.setdefault(sku, set()).add(str(order.get("orderId")))
            # lineItemCost = Stueckpreis x Menge (Spec); Summe ueber alle Bestellungen.
            amount = _amount(line.get("lineItemCost")) or _amount(line.get("total")) or 0.0
            revenue[sku] = revenue.get(sku, 0.0) + amount
            sold_on = _order_date(order)
            last_sale[sku] = max(last_sale.get(sku, sold_on), sold_on)

    reported_row, reported = await _reported_partials(session)
    newly_reported: list[str] = []
    for sku, qty in sold_qty.items():
        listing = by_sku[sku]
        item = listing.item
        if listing.status == ListingStatus.ENDED.value:
            late = sorted(order_ids[sku] - _reported_orders(reported, sku))
            if late:
                result.after_end.append(f"{_label(item)} (eBay-Bestellung {', '.join(late)}) — {_after_end_hint(item)}")
                newly_reported.append(f"{sku}|{','.join(late)}")
            continue
        if item.status == InventoryStatus.SOLD.value:
            # Anderswo schon verkauft und trotzdem auf eBay bestellt: Sebastian
            # muss mit dem eBay-Kaeufer klaeren (stornieren). Einmal melden.
            # Sind noch Stuecke uebrig, laeuft das Angebot weiter und muss beendbar bleiben.
            if only is not None or qty >= (item.quantity or 1):
                listing.status = ListingStatus.SOLD.value
            key = f"double|{sku}|{','.join(sorted(order_ids[sku]))}"
            if key not in reported:
                orders_text = ", ".join(sorted(order_ids[sku]))
                result.double_sales.append(f"{_label(item)} (eBay-Bestellung {orders_text})")
                newly_reported.append(key)
            continue
        if qty < (item.quantity or 1):
            key = f"{sku}|{','.join(sorted(order_ids[sku]))}"
            if key not in reported:
                result.partial.append(f"{_label(item)}: {qty} von {item.quantity} verkauft")
                newly_reported.append(key)
            continue
        price, sold_on = revenue[sku], last_sale[sku]
        others = apply_ebay_sale(item, listing, price, sold_on, qty)
        running = await _cancel_open_posting_jobs(session, [x.id for x in others], now)
        open_elsewhere = [(x.platform, x.url) for x in others]
        result.sold.append(SaleNotice(_label(item), price, open_elsewhere, running, pick_text(item)))
        logger.info("ebay.sold", item_id=item.id, listing_id=listing.id, price=price, open_elsewhere=len(others))

    # Beim Beenden (`only`) ist das Angebot schon zurueckgezogen.
    for listing in by_sku.values() if only is None else ():
        if listing.item.status != InventoryStatus.SOLD.value or listing.status not in OPEN_LISTING_STATUSES:
            continue
        key = f"running|{listing.ebay_sku}|"
        if key not in reported:
            result.still_running.append(_label(listing.item))
            newly_reported.append(key)

    if newly_reported:
        value = json.dumps((reported + newly_reported)[-_REPORTED_KEEP:])
        if reported_row is None:
            # "internal": Zustand, keine Einstellung; die Einstellungsseite blendet ihn aus.
            session.add(AppSetting(key=SETTING_REPORTED_PARTIALS, value=value, category="internal"))
        else:
            reported_row.value = value
    return result


def format_sync_message(result: SyncResult) -> str | None:
    """Telegram-Text, nur wenn es etwas zu tun gibt."""
    lines: list[str] = []
    for sale in result.sold:
        price = f"{sale.price:.2f}".replace(".", ",")
        lines.append(f"✅ Auf eBay verkauft: {sale.item_label} für {price} €")
        if sale.pick:
            lines.append(f"   📦 {sale.pick}")
        for platform, url in sale.open_elsewhere:
            target = url or "ohne Adresse"
            lines.append(f"   ↳ {platform.title()}-Anzeige von Hand löschen: {target}")
        if sale.posting_running:
            lines.append("   ↳ Kleinanzeigen-Agent stellt gerade ein — Anzeige prüfen und löschen")
    for text in result.double_sales:
        lines.append(f"🔴 Doppelt verkauft: {text} — Posten war schon anderswo verkauft, eBay-Käufer kontaktieren")
    for label in result.still_running:
        lines.append(
            f"🔴 Anderswo verkauft, eBay-Angebot läuft noch: {label} — "
            "in der App unter „Fällige Anpassungen“ beenden, sonst droht ein Doppelverkauf"
        )
    for text in result.after_end:
        lines.append(f"🟠 Bestellung zu einem beendeten eBay-Angebot: {text}")
    for text in result.partial:
        lines.append(f"🟡 Teilverkauf auf eBay: {text} — in der App aufteilen, sobald das eBay-Angebot beendet ist")
    return "\n".join(lines) if lines else None
