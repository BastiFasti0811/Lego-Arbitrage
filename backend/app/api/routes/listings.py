"""Listing-Lifecycle: manuell gepflegte eigene Anzeigen (ADR 0002).

Eigene Router-Datei, weil inventory.py bereits >700 Zeilen traegt.
Kein Import aus inventory.py — sonst Zirkularimport, denn inventory.py
bettet ListingResponse in seine InventoryResponse ein.
"""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from types import MappingProxyType

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import AIProviderError
from app.config import settings
from app.models import get_session
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import OPEN_LISTING_STATUSES, Listing, ListingStatus, PriceChangeSource
from app.security.link_url import OptionalLinkUrl
from app.services import ebay_listing, ebay_tracking
from app.services.ebay_api import (
    EbayClient,
    EbayConfig,
    EbayConfirmationError,
    EbayDryRunError,
    EbayError,
    EbayInputError,
    EbayNotConfiguredError,
    is_configured,
)
from app.services.listing_check import days_online, item_label
from app.services.listing_lock import lock_item, lock_listing
from app.services.listing_prepare import (
    ListingPrepareError,
    activate_draft,
    apply_text,
    check_item_can_be_listed,
    draft_price,
    prepare_listing_draft,
    write_text,
)
from app.services.listing_rules import (
    DropBlock,
    apply_price_change,
    compute_next_check,
    cost_floor,
    default_min_price,
    default_price_type,
    dismiss_suggestion,
    effective_floor,
    evaluate_drop,
    has_interest,
    is_at_floor,
    is_snoozed,
    snooze_suggestion,
    validate_activation,
)
from app.services.pricing_rules import DEFAULT_RULES, AutoPricing, PricingRules, load_auto_pricing, load_rules
from app.services.shipping import shipping_cost_for, shipping_costs_for_active
from app.tasks import ebay_sync

logger = structlog.get_logger()
router = APIRouter()
# Uebersicht "Faellige Anpassungen" ueber alle Posten, gemountet unter /api/listings.
overview_router = APIRouter()


class ListingCreate(BaseModel):
    platform: str
    current_price: float
    listed_at: date | None = None
    url: OptionalLinkUrl = None
    min_price: float | None = None
    price_type: str | None = None
    # Leer: Vorgabe aus den Preisregeln.
    check_interval_days: int | None = None
    price_drop_percent: float | None = None


class ListingUpdate(BaseModel):
    current_price: float | None = None
    url: OptionalLinkUrl = None
    min_price: float | None = None
    status: str | None = None  # nur ACTIVE <-> PAUSED
    price_type: str | None = None
    check_interval_days: int | None = None
    price_drop_percent: float | None = None
    title: str | None = None
    body: str | None = None
    price_reason: str | None = Field(default=None, max_length=500)  # Grund zu current_price
    view_count: int | None = Field(default=None, ge=0, le=2_000_000_000)
    watcher_count: int | None = Field(default=None, ge=0, le=2_000_000_000)


class ListingPrepareRequest(BaseModel):
    platform: str
    price: float | None = None


class ListingActivateRequest(BaseModel):
    """Nach dem Einstellen: nur die Adresse ist Pflicht, der Rest kommt vom Entwurf."""

    # Kein LinkUrl: activate_draft prueft Schema und Plattform-Host selbst (400).
    url: str = Field(min_length=1, max_length=2000)
    current_price: float | None = None
    listed_at: date | None = None
    min_price: float | None = None


class PriceChangeResponse(BaseModel):
    id: int
    changed_at: datetime
    old_price: float
    new_price: float
    reason: str | None = None
    source: str | None = None

    model_config = {"from_attributes": True}


class ListingResponse(BaseModel):
    id: int
    platform: str
    status: str
    price_type: str
    title: str | None
    body: str | None
    platform_category: str | None
    listed_at: date | None
    current_price: float | None
    url: str | None
    min_price: float | None
    check_interval_days: int
    price_drop_percent: float
    next_check_at: datetime | None
    suggested_price: float | None
    suggestion_reason: str | None
    suggestion_at: datetime | None
    snoozed_until: datetime | None
    at_floor: bool
    price_note: str | None = None
    view_count: int | None = None
    watcher_count: int | None = None
    price_changes: list[PriceChangeResponse]
    created_at: datetime
    # eBay-Artikelnummer, wenn die App das Listing ueber die Sell API eingestellt hat.
    ebay_listing_id: str | None = None
    # Aendern und Beenden gehen an eBay und brauchen `confirm_ebay=true`.
    via_ebay_api: bool = False

    model_config = {"from_attributes": True}


class EndedListingResponse(ListingResponse):
    # Was der Abgleich beim Beenden gefunden hat (derselbe Text geht per Telegram raus).
    sync_message: str | None = None


class PreparedListingResponse(BaseModel):
    listing: ListingResponse
    # "KI", "VORLAGE" (KI ausgefallen) oder "ENTWURF" (vorhandener Text)
    text_source: str
    warning: str | None = None


def to_listing_response(listing: Listing) -> ListingResponse:
    at_floor = (
        listing.status == ListingStatus.ACTIVE.value
        and listing.min_price is not None
        and listing.current_price is not None
        and listing.current_price <= listing.min_price
    )
    return ListingResponse(
        id=listing.id,
        platform=listing.platform,
        status=listing.status,
        price_type=listing.price_type,
        title=listing.title,
        body=listing.body,
        platform_category=listing.platform_category,
        listed_at=listing.listed_at,
        current_price=listing.current_price,
        url=listing.url,
        min_price=listing.min_price,
        check_interval_days=listing.check_interval_days,
        price_drop_percent=listing.price_drop_percent,
        next_check_at=listing.next_check_at,
        suggested_price=listing.suggested_price,
        suggestion_reason=listing.suggestion_reason,
        suggestion_at=listing.suggestion_at,
        snoozed_until=listing.snoozed_until,
        at_floor=at_floor,
        price_note=listing.price_note,
        view_count=listing.view_count,
        watcher_count=listing.watcher_count,
        price_changes=[PriceChangeResponse.model_validate(change) for change in listing.price_changes],
        created_at=listing.created_at,
        ebay_listing_id=getattr(listing, "ebay_listing_id", None),
        via_ebay_api=bool(getattr(listing, "ebay_offer_id", None)) and ebay_listing.is_api_listing(listing),
    )


def open_listing_responses(item: InventoryItem) -> list[ListingResponse]:
    return [to_listing_response(x) for x in item.listings if x.status in OPEN_LISTING_STATUSES]


async def _get_item(item_id: int, session: AsyncSession) -> InventoryItem:
    result = await session.execute(select(InventoryItem).where(InventoryItem.id == item_id))
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail=f"Inventory item {item_id} not found")
    return item


async def _get_listing(item_id: int, listing_id: int, session: AsyncSession) -> Listing:
    result = await session.execute(
        select(Listing).where(Listing.id == listing_id, Listing.item_id == item_id)
    )
    listing = result.scalar_one_or_none()
    if not listing:
        raise HTTPException(status_code=404, detail="Listing nicht gefunden")
    return listing


def _text_basis(listing: Listing) -> tuple:
    return listing.status, listing.current_price, listing.title, listing.body


def _item_basis(item: InventoryItem) -> tuple:
    """Alles am Posten, was im Anzeigentext landet, plus sein Status."""
    return item.status, item.set_number, item.set_name, item.condition, item.notes, item.quantity


async def _lock_if_unchanged(
    session: AsyncSession, item_id: int, item_basis: tuple, listing_id: int | None, basis: tuple | None
) -> None:
    """Nach dem KI-Aufruf sperren, vor dem Speichern: Er dauert bis zu Minuten, so lange soll niemand warten.

    Liest nur Spalten und ohne Autoflush, damit die noch nicht gespeicherten Texte an den
    Objekten bleiben. Ein neuer Entwurf hat noch keine `listing_id`."""
    options = {"autoflush": False}
    row = await session.execute(
        select(
            InventoryItem.status,
            InventoryItem.set_number,
            InventoryItem.set_name,
            InventoryItem.condition,
            InventoryItem.notes,
            InventoryItem.quantity,
        )
        .where(InventoryItem.id == item_id)
        .with_for_update()
        .execution_options(**options)
    )
    unchanged = row.one_or_none() == item_basis
    if listing_id is not None:
        row = await session.execute(
            select(Listing.status, Listing.current_price, Listing.title, Listing.body)
            .where(Listing.id == listing_id)
            .with_for_update()
            .execution_options(**options)
        )
        unchanged = unchanged and row.one_or_none() == basis
    if not unchanged:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Posten oder Listing wurde inzwischen geändert — bitte noch einmal")


async def _lock_item(item_id: int, session: AsyncSession) -> InventoryItem:
    """Fuer Routen, die ein Listing anlegen oder einen Entwurf des Postens uebernehmen."""
    item = await lock_item(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Inventory item {item_id} not found")
    return item


async def _lock_listing(item_id: int, listing_id: int, session: AsyncSession) -> tuple[InventoryItem, Listing]:
    """Fuer Routen, die den Stand eines Listings pruefen und dann schreiben oder eBay aufrufen."""
    item, listing = await lock_listing(session, item_id, listing_id)
    if item is None or listing is None:
        raise HTTPException(status_code=404, detail="Listing nicht gefunden")
    return item, listing


# ── eBay Sell API (Nachtrag ADR 0002 vom 02.11.2026) ──────────────────

PHOTO_STORAGE_ROOT = Path(settings.media_root) / "inventory_photos"


def ebay_client(confirmed: bool) -> EbayClient:
    """Eigene Funktion, damit Tests sie ersetzen koennen.

    `confirmed` kommt aus `confirm_ebay` der Anfrage: Die App setzt es erst, wenn
    Sebastian im Dialog zugestimmt hat (#49)."""
    return EbayClient(EbayConfig.from_settings(), confirmed=confirmed)


def _ebay_http_error(exc: EbayError) -> HTTPException:
    # Eingabe unvollstaendig: 400. Nicht eingerichtet, Testmodus oder nicht bestaetigt: 409.
    # Tageslimit: 429. eBay lehnt ab: 502 mit eBays Text.
    if isinstance(exc, EbayInputError):
        return HTTPException(status_code=400, detail=exc.detail)
    if isinstance(exc, EbayNotConfiguredError | EbayDryRunError | EbayConfirmationError):
        return HTTPException(status_code=409, detail=exc.detail)
    if isinstance(exc, ebay_listing.EbayLimitError):
        return HTTPException(status_code=429, detail=exc.detail)
    return HTTPException(status_code=502, detail=exc.detail)


async def _push_ebay_price(listing: Listing, item: InventoryItem, new_price: float, confirmed: bool) -> None:
    """Preisaenderung eines per API eingestellten eBay-Angebots zuerst zu eBay
    schicken; lehnt eBay ab, bleibt der Preis in der App unveraendert."""
    if not ebay_listing.is_api_listing(listing) or listing.status != ListingStatus.ACTIVE.value:
        return
    if new_price == listing.current_price:
        return
    try:
        async with ebay_client(confirmed) as client:
            await ebay_listing.push_price(listing, item, new_price, client)
    except EbayError as exc:
        raise _ebay_http_error(exc) from exc


@router.get("/{item_id}/listings", response_model=list[ListingResponse])
async def list_listings(item_id: int, session: AsyncSession = Depends(get_session)):
    """Alle Listings inkl. Historie, neueste zuerst."""
    item = await _get_item(item_id, session)
    ordered = sorted(item.listings, key=lambda x: x.created_at, reverse=True)
    return [to_listing_response(x) for x in ordered]


@router.post("/{item_id}/listings/prepare", response_model=PreparedListingResponse)
async def prepare_listing(item_id: int, data: ListingPrepareRequest, session: AsyncSession = Depends(get_session)):
    """"Inserat vorbereiten": legt den Entwurf mit Text und Preisvorschlag an
    oder nimmt den vorhandenen. Der einzige Textweg (ADR 0002: eingestellt
    wird von Hand). Faellt die KI aus, kommt die Vorlage mit Warnung statt 503,
    damit der Klick nie ins Leere geht."""
    item = await _get_item(item_id, session)
    item_basis, basis = _item_basis(item), {x.id: _text_basis(x) for x in item.listings}
    try:
        prepared = await prepare_listing_draft(
            item, data.platform, price=data.price, rules=await load_rules(session)
        )
    except ListingPrepareError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    listing_id = None if prepared.created else prepared.listing.id
    await _lock_if_unchanged(session, item_id, item_basis, listing_id, basis.get(listing_id))
    if prepared.created:
        session.add(prepared.listing)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=400, detail=f"Es gibt schon ein offenes Listing auf {prepared.listing.platform}"
        ) from None
    await session.refresh(prepared.listing)
    logger.info(
        "listing.prepared",
        item_id=item.id,
        platform=prepared.listing.platform,
        created=prepared.created,
        text_source=prepared.text_source.value,
    )
    return PreparedListingResponse(
        listing=to_listing_response(prepared.listing),
        text_source=prepared.text_source.value,
        warning=prepared.warning,
    )


@router.post("/{item_id}/listings/{listing_id}/refresh-text", response_model=ListingResponse)
async def refresh_listing_text(item_id: int, listing_id: int, session: AsyncSession = Depends(get_session)):
    """KI schreibt Titel/Body neu — nur fuer offene Listings. Preis kommt vom
    laufenden Listing (ACTIVE/PAUSED), vom Preisvorschlag des Entwurfs oder
    sonst aus derselben Fallback-Kette wie beim Vorbereiten."""
    listing = await _get_listing(item_id, listing_id, session)
    if listing.status not in OPEN_LISTING_STATUSES:
        raise HTTPException(status_code=400, detail="Beendete Listings sind Historie und unveraenderlich")
    item = await _get_item(item_id, session)
    if item.status == InventoryStatus.SOLD.value:
        raise HTTPException(status_code=400, detail="Verkaufte Artikel lassen sich nicht neu einstellen")

    # Ein vorbereiteter Entwurf traegt seinen Preisvorschlag schon selbst.
    rules = await load_rules(session)
    price = draft_price(item, listing, None, rules)
    if listing.status == ListingStatus.DRAFT.value and listing.current_price is not None:
        price = listing.current_price
    if price is None:
        raise HTTPException(status_code=400, detail="Kein Preis ermittelbar — bitte Preis angeben")

    try:
        text = await write_text(
            item,
            platform=listing.platform,
            price=price,
            price_type=listing.price_type,
            sales_mode=rules.sales_mode,
        )
    except AIProviderError as exc:
        raise HTTPException(status_code=503, detail=exc.detail) from exc

    await _lock_if_unchanged(session, item_id, _item_basis(item), listing_id, _text_basis(listing))
    apply_text(listing, item, text, rules.sales_mode)
    await session.commit()
    await session.refresh(listing)
    logger.info("listing.text_refreshed", item_id=item_id, listing_id=listing_id, platform=listing.platform)
    return to_listing_response(listing)


@router.post("/{item_id}/listings", response_model=ListingResponse)
async def create_listing(item_id: int, data: ListingCreate, session: AsyncSession = Depends(get_session)):
    """Als eingestellt markieren: Mensch hat die Anzeige angelegt, wir merken sie.

    Gibt es dafuer schon eine offene DRAFT-Zeile (KI-Text vorbereitet), wird
    SIE aktiviert statt eine zweite Zeile anzulegen — der partial-unique-Index
    liesse das ohnehin nicht zu. Titel/Body/platform_category bleiben dabei
    unangetastet. Bei ACTIVE/PAUSED bleibt es bei 400."""
    item = await _lock_item(item_id, session)
    try:
        check_item_can_be_listed(item)
    except ListingPrepareError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    platform = data.platform.strip().upper()
    rules = await load_rules(session)
    interval = rules.first_drop_days if data.check_interval_days is None else data.check_interval_days
    drop_percent = rules.drop_percent if data.price_drop_percent is None else data.price_drop_percent
    min_price = data.min_price
    if min_price is None:
        shipping_cost = await shipping_cost_for(session, item, data.current_price)
        min_price = default_min_price(data.current_price, cost_floor(item, platform, shipping_cost, rules))
    error = validate_activation(platform, data.current_price, min_price)
    if error:
        raise HTTPException(status_code=400, detail=error)
    if interval < 1:
        raise HTTPException(status_code=400, detail="check_interval_days muss mindestens 1 sein")
    if not 0 <= drop_percent < 100:
        raise HTTPException(status_code=400, detail="price_drop_percent muss zwischen 0 und 99 liegen")
    existing = next(
        (x for x in item.listings if x.platform == platform and x.status in OPEN_LISTING_STATUSES), None
    )
    if existing is not None and existing.status != ListingStatus.DRAFT.value:
        raise HTTPException(status_code=400, detail=f"Es gibt schon ein offenes Listing auf {platform}")

    listed_at = data.listed_at or date.today()
    if existing is not None:
        listing = existing
        listing.status = ListingStatus.ACTIVE.value
        listing.price_type = data.price_type or default_price_type(platform)
        listing.listed_at = listed_at
        listing.current_price = data.current_price
        listing.url = (data.url or "").strip() or None
        listing.price_note = None
        listing.min_price = min_price
        listing.check_interval_days = interval
        listing.price_drop_percent = drop_percent
        listing.next_check_at = compute_next_check(listed_at, interval)
    else:
        listing = Listing(
            item_id=item.id,
            platform=platform,
            status=ListingStatus.ACTIVE.value,
            price_type=(data.price_type or default_price_type(platform)),
            listed_at=listed_at,
            current_price=data.current_price,
            url=(data.url or "").strip() or None,
            min_price=min_price,
            check_interval_days=interval,
            price_drop_percent=drop_percent,
            next_check_at=compute_next_check(listed_at, interval),
        )
        session.add(listing)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=400, detail=f"Es gibt schon ein offenes Listing auf {platform}") from None
    await session.refresh(listing)
    logger.info(
        "listing.activated",
        item_id=item.id,
        platform=platform,
        price=data.current_price,
        reactivated=existing is not None,
    )
    return to_listing_response(listing)


@router.post("/{item_id}/listings/{listing_id}/activate", response_model=ListingResponse)
async def activate_listing(
    item_id: int, listing_id: int, data: ListingActivateRequest, session: AsyncSession = Depends(get_session)
):
    """Entwurf -> aktiv, sobald die Anzeige steht: URL einfuegen genuegt.

    Preis kommt vom Entwurf (ausser er wird mitgeschickt), Datum ist heute,
    Schmerzgrenze die Kosten-Untergrenze — wie bei "Als eingestellt markieren"."""
    item, listing = await _lock_listing(item_id, listing_id, session)
    if listing.status != ListingStatus.DRAFT.value:
        raise HTTPException(status_code=400, detail="Nur ein Entwurf laesst sich aktiv schalten")
    price = data.current_price if data.current_price is not None else listing.current_price
    try:
        activate_draft(
            listing,
            item,
            url=data.url,
            price=data.current_price,
            min_price=data.min_price,
            listed_at=data.listed_at,
            shipping_cost=await shipping_cost_for(session, item, price),
            rules=await load_rules(session),
        )
    except ListingPrepareError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    price = listing.current_price
    await session.commit()
    await session.refresh(listing)
    logger.info("listing.activated", item_id=item_id, platform=listing.platform, price=price, via="url")
    return to_listing_response(listing)


@router.patch("/{item_id}/listings/{listing_id}", response_model=ListingResponse)
async def update_listing(
    item_id: int,
    listing_id: int,
    data: ListingUpdate,
    confirm_ebay: bool = False,
    session: AsyncSession = Depends(get_session),
):
    item, listing = await _lock_listing(item_id, listing_id, session)
    if listing.status not in OPEN_LISTING_STATUSES:
        raise HTTPException(status_code=400, detail="Beendete Listings sind Historie und unveraenderlich")

    target_price = data.current_price if data.current_price is not None else listing.current_price
    target_min = data.min_price if data.min_price is not None else listing.min_price
    if data.current_price is not None and (target_price is None or target_price <= 0):
        raise HTTPException(status_code=400, detail="Preis muss groesser 0 sein")
    if data.min_price is not None and (target_min is None or target_min <= 0):
        raise HTTPException(status_code=400, detail="Schmerzgrenze muss groesser 0 sein")
    price_or_min_touched = data.current_price is not None or data.min_price is not None
    if price_or_min_touched and target_min is not None and target_price is not None and target_min > target_price:
        raise HTTPException(status_code=400, detail="Schmerzgrenze liegt ueber dem Preis")
    if data.check_interval_days is not None and data.check_interval_days < 1:
        raise HTTPException(status_code=400, detail="check_interval_days muss mindestens 1 sein")
    if data.price_drop_percent is not None and not 0 <= data.price_drop_percent < 100:
        raise HTTPException(status_code=400, detail="price_drop_percent muss zwischen 0 und 99 liegen")

    if data.status is not None:
        allowed = {ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value}
        if data.status not in allowed or listing.status not in allowed:
            raise HTTPException(status_code=400, detail="Nur Wechsel zwischen ACTIVE und PAUSED erlaubt")
        if data.status != listing.status and ebay_listing.is_api_listing(listing):
            raise HTTPException(status_code=400, detail="eBay-Festpreisangebote lassen sich nicht pausieren — beenden")
        listing.status = data.status

    text_changed = any(
        getattr(data, field) is not None and getattr(data, field) != getattr(listing, field)
        for field in ("title", "body")
    )
    if text_changed and ebay_listing.is_api_listing(listing) and listing.status != ListingStatus.DRAFT.value:
        # Text-Updates schickt die App (noch) nicht zu eBay; sonst zeigte sie etwas anderes als eBay.
        raise HTTPException(status_code=400, detail="Text eines laufenden eBay-Angebots bitte direkt in eBay ändern")

    if data.min_price is not None and data.min_price != listing.min_price:
        # Neue Schmerzgrenze: der einmalige Hinweis darf wieder kommen.
        listing.floor_notified_at = None

    for field in ("url", "min_price", "price_type", "check_interval_days", "price_drop_percent", "title", "body"):
        value = getattr(data, field)
        if value is not None:
            setattr(listing, field, value)

    for field in ("view_count", "watcher_count"):
        value = getattr(data, field)
        if value is not None:
            setattr(listing, field, value)
            listing.engagement_at = datetime.now(UTC)

    if data.current_price is not None and listing.status == ListingStatus.DRAFT.value:
        # Noch nicht eingestellt: kein alter Anzeigenpreis, also keine Preisaenderung
        # und kein Check-Termin -- beides beginnt erst mit der Aktivierung.
        listing.current_price = data.current_price
        listing.price_note = None
    elif data.current_price is not None:
        await _push_ebay_price(listing, item, data.current_price, confirm_ebay)
        change = apply_price_change(
            listing,
            data.current_price,
            datetime.now(UTC),
            reason=(data.price_reason or "").strip() or "Von Hand geändert",
            source=PriceChangeSource.MANUAL,
            rules=await load_rules(session),
        )
        if change is not None:
            session.add(change)

    await session.commit()
    await session.refresh(listing)
    return to_listing_response(listing)


@router.post("/{item_id}/listings/{listing_id}/end", response_model=EndedListingResponse)
async def end_listing(
    item_id: int, listing_id: int, confirm_ebay: bool = False, session: AsyncSession = Depends(get_session)
):
    """Anzeige geloescht/abgelaufen — Zeile bleibt als Historie (ENDED).

    Ein per API eingestelltes Angebot wird auf eBay zurueckgezogen und mit seinen
    Bestellungen abgeglichen. War es schon verkauft, ist das Listing danach SOLD."""
    _item, listing = await _lock_listing(item_id, listing_id, session)
    if listing.status not in OPEN_LISTING_STATUSES:
        raise HTTPException(status_code=400, detail="Listing ist bereits beendet")
    found = ebay_listing.SyncResult()
    if ebay_listing.is_api_listing(listing) and listing.status != ListingStatus.DRAFT.value:
        try:
            async with ebay_client(confirm_ebay) as client:
                found = await ebay_listing.end_and_sync(session, listing, client)
        except EbayError as exc:
            raise _ebay_http_error(exc) from exc
    else:
        listing.status = ListingStatus.ENDED.value
    await session.commit()
    message, _sent = await ebay_sync.report(found)
    await session.refresh(listing)
    return EndedListingResponse(**to_listing_response(listing).model_dump(), sync_message=message)


@router.delete("/{item_id}/listings/{listing_id}")
async def delete_listing(item_id: int, listing_id: int, session: AsyncSession = Depends(get_session)):
    """Fuer Fehleingaben — loescht die Zeile samt Preis-Historie endgueltig."""
    _item, listing = await _lock_listing(item_id, listing_id, session)
    if listing.ebay_offer_id and listing.status in (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value):
        raise HTTPException(status_code=409, detail="Läuft auf eBay — erst beenden, dann löschen")
    await session.delete(listing)
    await session.commit()
    return {"status": "deleted", "id": listing_id}


# ── Anpassungsvorschlaege (Tages-Check, PR 3) ─────────────────────────


async def _lock_open_suggestion(
    item_id: int, listing_id: int, session: AsyncSession
) -> tuple[InventoryItem, Listing]:
    """Unter der Sperre geprueft: Von zwei gleichzeitigen Klicks bekommt der zweite 400."""
    item, listing = await _lock_listing(item_id, listing_id, session)
    if listing.status != ListingStatus.ACTIVE.value:
        raise HTTPException(status_code=400, detail="Vorschlaege gibt es nur fuer aktive Listings")
    if listing.suggested_price is None:
        raise HTTPException(status_code=400, detail="Kein offener Preisvorschlag")
    return item, listing


@router.post("/{item_id}/listings/{listing_id}/suggestion/accept", response_model=ListingResponse)
async def accept_suggestion(
    item_id: int, listing_id: int, confirm_ebay: bool = False, session: AsyncSession = Depends(get_session)
):
    """"Uebernommen": Sebastian hat den Preis in der Anzeige selbst geaendert.
    Setzt current_price, schreibt das Price-Change-Event, plant neu."""
    item, listing = await _lock_open_suggestion(item_id, listing_id, session)
    new_price = listing.suggested_price
    # Seit dem Vorschlag kann sich alles geaendert haben, worauf er beruht.
    if item.status != InventoryStatus.HOLDING.value:
        raise HTTPException(status_code=400, detail="Der Artikel ist nicht mehr im Bestand — Preis bleibt")
    if has_interest(listing):
        raise HTTPException(
            status_code=400, detail="Die Anzeige hat Aufrufe oder Beobachter, der Preis bleibt — bitte verwerfen"
        )
    if listing.min_price is not None and new_price < listing.min_price:
        raise HTTPException(status_code=400, detail="Vorschlag liegt unter der Schmerzgrenze")
    rules = await load_rules(session)
    shipping_cost = await shipping_cost_for(session, item, listing.current_price)
    costs = cost_floor(item, listing.platform, shipping_cost, rules)
    if costs is None:
        raise HTTPException(
            status_code=400, detail="Ohne Einkaufspreis keine Preissenkung — Einkaufspreis eintragen oder verwerfen"
        )
    if new_price < costs:
        raise HTTPException(
            status_code=400, detail=f"Vorschlag liegt unter der Kosten-Untergrenze ({costs:.2f} €) — bitte verwerfen"
        )
    old_price = listing.current_price
    await _push_ebay_price(listing, item, new_price, confirm_ebay)
    change = apply_price_change(
        listing,
        new_price,
        datetime.now(UTC),
        reason=listing.suggestion_reason or "Preisvorschlag übernommen",
        source=PriceChangeSource.SUGGESTION,
        rules=rules,
    )
    if change is not None:
        session.add(change)
    await session.commit()
    await session.refresh(listing)
    logger.info("listing.suggestion_accepted", item_id=item_id, listing_id=listing_id, old=old_price, new=new_price)
    return to_listing_response(listing)


@router.post("/{item_id}/listings/{listing_id}/suggestion/snooze", response_model=ListingResponse)
async def snooze_listing_suggestion(item_id: int, listing_id: int, session: AsyncSession = Depends(get_session)):
    """"Spaeter": Vorschlag bleibt offen, 3 Tage keine Erinnerung."""
    _item, listing = await _lock_open_suggestion(item_id, listing_id, session)
    snooze_suggestion(listing, datetime.now(UTC))
    await session.commit()
    await session.refresh(listing)
    logger.info("listing.suggestion_snoozed", item_id=item_id, listing_id=listing_id)
    return to_listing_response(listing)


@router.post("/{item_id}/listings/{listing_id}/suggestion/dismiss", response_model=ListingResponse)
async def dismiss_listing_suggestion(item_id: int, listing_id: int, session: AsyncSession = Depends(get_session)):
    """"Verwerfen": Vorschlag weg, Preis bleibt, naechster Check in einem Intervall."""
    _item, listing = await _lock_open_suggestion(item_id, listing_id, session)
    dismiss_suggestion(listing, datetime.now(UTC))
    await session.commit()
    await session.refresh(listing)
    logger.info("listing.suggestion_dismissed", item_id=item_id, listing_id=listing_id)
    return to_listing_response(listing)


class DueListingEntry(BaseModel):
    item_id: int
    item_label: str
    condition: str | None
    days_online: int | None
    snoozed: bool
    # Hoehere aus Schmerzgrenze und Kosten-Untergrenze, None ohne beide.
    floor: float | None = None
    block: DropBlock | None = None  # nur in `blocked`
    listing: ListingResponse


class AutoPricingResponse(BaseModel):
    enabled: bool
    confirmed: int
    required: int
    active: bool


class DueAdjustmentsResponse(BaseModel):
    # Zahl fuer das Menue-Badge: offene, nicht zurueckgestellte Vorschlaege plus Leichen.
    due_count: int
    suggestions: list[DueListingEntry]
    at_floor: list[DueListingEntry]
    sold_leftovers: list[DueListingEntry]
    # Alt genug fuer eine Senkung, aber gesperrt: Einkaufspreis fehlt, Interesse, Hoechstzahl.
    blocked: list[DueListingEntry] = []
    auto_pricing: AutoPricingResponse | None = None


_BLOCKS_SHOWN = (DropBlock.NO_PURCHASE_PRICE, DropBlock.INTEREST, DropBlock.MAX_DROPS)


def build_due_overview(
    items,
    now: datetime,
    rules: PricingRules = DEFAULT_RULES,
    shipping_costs: Mapping[int, float | None] = MappingProxyType({}),
    auto_pricing: AutoPricing | None = None,
) -> DueAdjustmentsResponse:
    suggestions: list[DueListingEntry] = []
    at_floor: list[DueListingEntry] = []
    leftovers: list[DueListingEntry] = []
    blocked: list[DueListingEntry] = []

    def entry(item, listing, floor=None, block=None) -> DueListingEntry:
        return DueListingEntry(
            item_id=item.id,
            item_label=item_label(item),
            condition=item.condition,
            days_online=days_online(listing, now),
            snoozed=is_snoozed(listing, now),
            floor=floor,
            block=block,
            listing=to_listing_response(listing),
        )

    for item in items:
        for listing in item.listings:
            if item.status == InventoryStatus.SOLD.value:
                if listing.status in (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value):
                    leftovers.append(entry(item, listing))
                continue
            if item.status != InventoryStatus.HOLDING.value or listing.status != ListingStatus.ACTIVE.value:
                continue
            costs = cost_floor(item, listing.platform, shipping_costs.get(listing.id), rules)
            floor = effective_floor(listing, costs)
            if listing.suggested_price is not None:
                suggestions.append(entry(item, listing, floor))
            elif is_at_floor(listing, costs):
                at_floor.append(entry(item, listing, floor))
            elif (block := evaluate_drop(listing, now, costs=costs, rules=rules).block) in _BLOCKS_SHOWN:
                blocked.append(entry(item, listing, floor, block))

    suggestions.sort(key=lambda e: (e.snoozed, -(e.days_online or 0), e.listing.id))
    for group in (at_floor, blocked):
        group.sort(key=lambda e: (-(e.days_online or 0), e.listing.id))
    due_count = sum(1 for e in suggestions if not e.snoozed) + len(leftovers)
    return DueAdjustmentsResponse(
        due_count=due_count,
        suggestions=suggestions,
        at_floor=at_floor,
        sold_leftovers=leftovers,
        blocked=blocked,
        auto_pricing=AutoPricingResponse(**vars(auto_pricing), active=auto_pricing.active) if auto_pricing else None,
    )


@overview_router.get("/due", response_model=DueAdjustmentsResponse)
async def due_adjustments(session: AsyncSession = Depends(get_session)):
    """"Faellige Anpassungen": offene Vorschlaege, Listings an der Schmerzgrenze
    und verkaufte Posten mit laufender Anzeige."""
    result = await session.execute(
        select(InventoryItem).where(
            InventoryItem.status.in_((InventoryStatus.HOLDING.value, InventoryStatus.SOLD.value))
        )
    )
    items = result.scalars().all()
    return build_due_overview(
        items,
        datetime.now(UTC),
        await load_rules(session),
        await shipping_costs_for_active(session, items),
        await load_auto_pricing(session),
    )


class EbayPublishResponse(ListingResponse):
    # Nur im Testmodus gesetzt: was an eBay gegangen waere. Der Entwurf bleibt Entwurf.
    dry_run_payload: dict | None = None


@router.post("/{item_id}/listings/{listing_id}/ebay/publish", response_model=EbayPublishResponse)
async def publish_on_ebay(
    item_id: int, listing_id: int, confirm_ebay: bool = False, session: AsyncSession = Depends(get_session)
):
    """eBay-Entwurf ueber die Sell API als Festpreisangebot einstellen.

    Nur auf ausdruecklichen Klick und mit `confirm_ebay=true`; es gibt keinen
    automatischen Aufruf. Im Testmodus kommen nur die gebauten Daten zurueck. Scheitert
    eBay nach dem Anlegen des Angebots, bleiben SKU und Angebots-ID gespeichert,
    damit der naechste Versuch dasselbe Angebot nimmt.

    Die Sperre bleibt bis zum Ende der eBay-Aufrufe: Wer in der Zeit Preis, Menge oder
    Status aendert, wartet und prueft danach den neuen Stand."""
    item, listing = await _lock_listing(item_id, listing_id, session)
    shipping_cost = await shipping_cost_for(session, item, listing.current_price)
    rules = await load_rules(session)
    try:
        async with ebay_client(confirm_ebay) as client:
            url = await ebay_listing.publish_listing(
                listing, item, client, photo_root=PHOTO_STORAGE_ROOT, shipping_cost=shipping_cost, rules=rules
            )
    except EbayDryRunError as exc:
        return EbayPublishResponse(**to_listing_response(listing).model_dump(), dry_run_payload=exc.payload)
    except EbayError as exc:
        if listing.ebay_sku or listing.ebay_offer_id:
            await session.commit()
        raise _ebay_http_error(exc) from exc
    await session.commit()
    await session.refresh(listing)
    logger.info(
        "listing.activated",
        item_id=item_id,
        platform=listing.platform,
        price=listing.current_price,
        via="ebay_api",
        url=url,
    )
    return EbayPublishResponse(**to_listing_response(listing).model_dump())


class EbayTrackingRequest(BaseModel):
    tracking_number: str = Field(min_length=1, max_length=100)
    carrier: ebay_tracking.Carrier
    order_id: str | None = Field(default=None, max_length=50)  # noetig bei mehreren Bestellungen


class EbayTrackingResponse(BaseModel):
    status: str  # "uploaded", "already_there" oder "dry_run"
    order_id: str | None
    tracking_number: str


@router.post("/{item_id}/listings/{listing_id}/ebay/tracking", response_model=EbayTrackingResponse)
async def send_tracking_to_ebay(
    item_id: int,
    listing_id: int,
    data: EbayTrackingRequest,
    confirm_ebay: bool = False,
    session: AsyncSession = Depends(get_session),
):
    """Sendungsnummer zur eBay-Bestellung dieses Listings melden. Die App speichert sie nicht.

    Ein zweiter Klick wartet und sieht dann, was der erste gemeldet hat."""
    _item, listing = await _lock_listing(item_id, listing_id, session)
    try:
        async with ebay_client(confirm_ebay) as client:
            result = await ebay_tracking.upload_tracking(
                listing, client, tracking_number=data.tracking_number, carrier=data.carrier, order_id=data.order_id
            )
    except EbayDryRunError as exc:
        return EbayTrackingResponse(
            status="dry_run", order_id=exc.payload["orderId"], tracking_number=exc.payload["trackingNumber"]
        )
    except EbayError as exc:
        raise _ebay_http_error(exc) from exc
    return EbayTrackingResponse(
        status=result.status, order_id=result.order_id, tracking_number=result.tracking_number
    )


class EbayStatusResponse(BaseModel):
    configured: bool
    environment: str
    dry_run: bool


@overview_router.get("/ebay/status", response_model=EbayStatusResponse)
async def ebay_status():
    """Ob die eBay-Anbindung eingerichtet ist (ohne Secrets preiszugeben)."""
    return EbayStatusResponse(
        configured=is_configured(), environment=settings.ebay_environment, dry_run=settings.ebay_dry_run
    )
