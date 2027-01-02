"""Inventory API - portfolio tracking and sell-signal management."""

from base64 import b64decode
from binascii import Error as BinasciiError
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from shutil import copy2, rmtree
from typing import Annotated
from uuid import uuid4

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from PIL import Image
from pydantic import BaseModel, BeforeValidator, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import AIProviderError, ItemDraft, get_provider, prepare_photo
from app.api.routes.listings import ListingResponse, open_listing_responses
from app.config import settings
from app.domain.market_freshness import is_market_price_stale
from app.domain.photos import PhotoKind, is_official, official_photo, own_photos
from app.domain.stock_location import (
    BOX_MAX_LENGTH,
    SLOT_MAX_LENGTH,
    location_input,
    normalize_box,
    normalize_slot,
    parse_free_text,
    sku_for,
)
from app.engine.market_consensus import PriceBasis
from app.engine.roi_calculator import calculate_realized_sale
from app.models import AnalysisHistoryEntry, DealFeedback, LegoSet, get_session
from app.models.inventory import (
    LEGO_PRODUCT_GROUP,
    PRODUCT_GROUP_SUGGESTIONS,
    InventoryItem,
    InventoryItemType,
    InventoryStatus,
)
from app.models.inventory_photo import InventoryPhoto
from app.models.listing import OPEN_LISTING_STATUSES, ListingStatus
from app.models.price import PriceSource
from app.models.valuation_run import (
    ValuationRun,
    ValuationRunItem,
    ValuationRunStatus,
    ValuationTrigger,
)
from app.scrapers import EbaySoldScraper
from app.scrapers.base import UndecodableResponseError
from app.security.link_url import OptionalLinkUrl
from app.services.catalog import (
    CatalogError,
    CatalogNotConfiguredError,
    CatalogNotFoundError,
    CatalogRateLimitedError,
    get_catalog,
)
from app.services.ebay_listing import is_api_listing
from app.services.goal_progress import lego_listing_counts
from app.services.listing_lock import lock_item
from app.services.official_image import fetch_official_image, sync_image_note
from app.services.picking import request_pick
from app.tasks.celery_app import celery_app

logger = structlog.get_logger()
router = APIRouter()

STALE_RUN_MINUTES = 30

PHOTO_STORAGE_ROOT = Path(settings.media_root) / "inventory_photos"
ALLOWED_IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
MAX_PHOTOS_PER_ITEM = settings.inventory_photo_max_count
MAX_PHOTO_BYTES = settings.inventory_photo_max_bytes
ABANDONED_DRAFT_AGE = timedelta(days=1)


def _blank_to_none(value):
    """Leerer oder nur aus Leerzeichen bestehender Lagerort wird zu NULL."""
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


# Postgres erzwingt die VARCHAR-Laengen des Modells und antwortet sonst mit
# einem 500. Die Grenzen hier spiegeln app/models/inventory.py, damit zu lange
# Eingaben als 422 zurueckkommen. SQLite in den Tests prueft das nicht.
StorageLocation = Annotated[Annotated[str, Field(max_length=200)] | None, BeforeValidator(_blank_to_none)]
# Erst vereinheitlichen ("Kiste 3" -> "B03"), dann gegen die Laenge pruefen.
LocationBox = Annotated[
    Annotated[str, Field(max_length=BOX_MAX_LENGTH)] | None,
    BeforeValidator(lambda value: normalize_box(location_input(value))),
]
LocationSlot = Annotated[
    Annotated[str, Field(max_length=SLOT_MAX_LENGTH)] | None,
    BeforeValidator(lambda value: normalize_slot(location_input(value))),
]


class InventoryPhotoUpload(BaseModel):
    filename: str
    content_type: str | None = None
    data_url: str


class InventoryPhotoUploadRequest(BaseModel):
    photos: list[InventoryPhotoUpload]


class InventoryAdd(BaseModel):
    item_type: str = InventoryItemType.LEGO.value
    # set_number, product_group und search_query erst nach der Normalisierung
    # pruefen: der Validator verwirft oder ersetzt sie je nach item_type, ein zu
    # langer Eingabewert ist dann folgenlos.
    set_number: str | None = None
    set_name: str = Field(max_length=300)
    product_group: str | None = None
    search_query: str | None = None
    theme: str | None = Field(default=None, max_length=100)
    image_url: OptionalLinkUrl = None
    buy_price: float | None = None
    buy_shipping: float = 0.0
    buy_date: date
    buy_platform: str | None = Field(default=None, max_length=100)
    buy_url: OptionalLinkUrl = None
    reference_url: OptionalLinkUrl = None
    condition: str = Field(default="NEW_SEALED", max_length=20)
    quantity: int = 1
    notes: str | None = None
    location_box: LocationBox = None
    location_slot: LocationSlot = None
    # Frueherer Freitext; zaehlt nicht als Lagerort, wenn er sich nicht zerlegen laesst.
    storage_location: StorageLocation = None

    @model_validator(mode="after")
    def _apply_type_rules(self):
        if self.item_type not in (t.value for t in InventoryItemType):
            raise ValueError(f"Unbekannter item_type: {self.item_type}")
        if self.item_type == InventoryItemType.LEGO.value:
            if not (self.set_number or "").strip():
                raise ValueError("Set-Nummer ist bei Lego-Artikeln Pflicht")
            self.product_group = LEGO_PRODUCT_GROUP
            if not (self.search_query or "").strip():
                self.search_query = f"LEGO {self.set_number}"
            self.search_query = (self.search_query or "").strip() or None
        else:
            self.set_number = None
            self.product_group = (self.product_group or "").strip() or "Diverses"
            self.search_query = (self.search_query or "").strip() or None
        for field, label, limit in (
            ("set_number", "Setnummer", 20),
            ("product_group", "Warengruppe", 100),
            ("search_query", "Such-Query", 300),
        ):
            value = getattr(self, field)
            if value is not None and len(value) > limit:
                raise ValueError(f"{label} darf höchstens {limit} Zeichen haben")
        if self.location_box is None and (parts := parse_free_text(self.storage_location)):
            self.location_box, self.location_slot = parts
        return self


class InventoryUpdate(BaseModel):
    set_name: str | None = Field(default=None, max_length=300)
    product_group: str | None = Field(default=None, max_length=100)
    search_query: str | None = Field(default=None, max_length=300)
    theme: str | None = Field(default=None, max_length=100)
    image_url: OptionalLinkUrl = None
    buy_price: float | None = None
    buy_shipping: float | None = None
    buy_date: date | None = None
    buy_platform: str | None = Field(default=None, max_length=100)
    buy_url: OptionalLinkUrl = None
    reference_url: OptionalLinkUrl = None
    condition: str | None = Field(default=None, max_length=20)
    quantity: int | None = None
    notes: str | None = None
    location_box: LocationBox = None
    location_slot: LocationSlot = None
    # Frueherer Freitext; zaehlt nicht als Lagerort, wenn er sich nicht zerlegen laesst.
    storage_location: StorageLocation = None

    @model_validator(mode="after")
    def _reject_null_product_group(self):
        if "product_group" in self.model_fields_set and self.product_group is None:
            raise ValueError("product_group darf nicht null sein")
        return self


class SellRequest(BaseModel):
    # Wie beim eBay-Abgleich: ein Betrag fuer den ganzen Posten, nicht pro Stueck.
    sell_price: float = Field(description="Gesamterloes fuer alle Stuecke des Postens in Euro, nicht der Stueckpreis")
    sell_date: date | None = None
    sell_platform: str | None = Field(default=None, max_length=100)


class SplitRequest(BaseModel):
    split_quantity: int


class InventoryPhotoResponse(BaseModel):
    id: int
    original_filename: str | None
    content_type: str | None
    created_at: datetime
    kind: str
    source: str | None

    model_config = {"from_attributes": True}


class InventoryResponse(BaseModel):
    id: int
    set_number: str | None
    set_name: str
    theme: str | None
    image_url: str | None
    item_type: str
    product_group: str
    search_query: str | None
    ai_price_min: float | None
    ai_price_max: float | None
    ai_analysis_at: datetime | None
    buy_price: float | None
    buy_shipping: float
    total_invested: float | None
    buy_date: date
    buy_platform: str | None
    buy_url: str | None
    reference_url: str | None
    condition: str
    quantity: int = 1
    notes: str | None
    sku: str | None
    location_box: str | None
    location_slot: str | None
    storage_location: str | None
    photos: list[InventoryPhotoResponse] = []
    listings: list[ListingResponse] = []
    current_market_price: float | None
    market_price_basis: str | None = None
    market_price_updated_at: datetime | None
    # Vom Server berechnet, damit die Oberflaeche dieselbe Altersregel nutzt
    # wie Bewertungslauf und Listing-Check (app.domain.market_freshness).
    market_price_stale: bool = False
    unrealized_profit: float | None
    unrealized_roi_percent: float | None
    sell_signal_active: bool
    sell_signal_reason: str | None
    status: str
    sell_price: float | None
    sell_date: date | None
    sell_platform: str | None
    realized_profit: float | None
    realized_roi_percent: float | None
    holding_days: int
    created_at: datetime

    model_config = {"from_attributes": True}


class SoldItemResponse(InventoryResponse):
    # Per eBay-API verkauft: Listing, ueber das die App die Sendungsnummer meldet.
    ebay_tracking_listing_id: int | None = None


class PortfolioSummary(BaseModel):
    total_items: int
    holding_items: int
    sold_items: int
    total_invested: float
    current_value: float
    unrealized_profit: float
    unrealized_roi_percent: float
    total_realized_profit: float
    sell_signals_active: int
    # Gehaltene Posten, deren Marktwert aelter als MARKET_MAX_AGE_DAYS ist.
    # Sie stecken weiter in current_value -- mit dem Wert, den sie zuletzt hatten.
    stale_market_values: int = 0
    # Zielzaehler Verkauf (projekt-ziel: 30 von 49 Lego-Posten inseriert, 15 verkauft).
    # Posten, nicht Stueck; "inseriert" heisst: mindestens eine Anzeige war je aktiv.
    lego_items: int = 0
    lego_listed: int = 0
    lego_sold: int = 0


class ValuationRunResponse(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime | None
    trigger: str
    status: str
    items_total: int
    items_valued: int
    items_skipped: int
    items_failed: int
    error: str | None

    model_config = {"from_attributes": True}


class ValuationRunItemResponse(BaseModel):
    set_number: str
    item_id: int | None
    outcome: str
    reason: str | None
    detail: str | None
    sources: list | None
    consensus_price: float | None

    model_config = {"from_attributes": True}


class ValuationRunDetailResponse(ValuationRunResponse):
    items: list[ValuationRunItemResponse] = []


class InventoryLookupResponse(BaseModel):
    id: int
    set_number: str
    set_name: str
    quantity: int
    # Kaufpreis ist seit der Inventar-Generalisierung optional — auch bei Lego.
    buy_price: float | None
    buy_date: date
    buy_platform: str | None
    # Damit der Dubletten-Hinweis zeigt, wo das vorhandene Exemplar liegt.
    location_box: str | None = None
    location_slot: str | None = None
    storage_location: str | None = None


class AnalyzeRequest(BaseModel):
    # Fliesst ungeprueft in den KI-Prompt ein — ohne Deckel waere das ein
    # unbegrenztes Prompt-Injection/Kosten-Ventil ueber ein einzelnes Feld.
    hints: str | None = Field(default=None, max_length=500)


class EbayPriceSummary(BaseModel):
    median: float
    sold_count: int | None
    is_reliable: bool
    source_url: str | None
    source: str  # EBAY_SOLD = erzielte Preise, EBAY_ACTIVE = nur Angebotspreise (Fallback)


class AnalyzeResponse(BaseModel):
    draft: ItemDraft
    ebay: EbayPriceSummary | None = None
    # Nur bei totem eBay gesetzt (Bot-Wall/Verbindungsabbruch) — anders als
    # ebay=None (echtes "keine Verkaeufe") darf dieser Fall nicht wie ein
    # stilles Fehlen aussehen, sonst verschwindet das Signal aus e500dfa/
    # b647429 genau an der Stelle, die es ausdruecklich erhalten sollte.
    ebay_error: str | None = None


_VALUATION_START_LOCK = 5_000_114  # pg_advisory_xact_lock, nur fuer den Start des Bewertungslaufs


async def _lock_valuation_start(session: AsyncSession) -> None:
    """Pruefen und Anlegen laufen nacheinander, bis zum Commit. SQLite schreibt ohnehin einzeln."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(select(func.pg_advisory_xact_lock(_VALUATION_START_LOCK)))


def is_run_blocking(run, now: datetime) -> bool:
    """Ob ein vorhandener Lauf einen neuen Start verhindert.

    Ein Lauf dauert gemessen elf Minuten; zwei parallele wuerden dieselben
    Quellen doppelt befragen. Ein abgestuerzter Worker laesst seinen Lauf
    dagegen auf `running` stehen — ohne Verfallsdatum bliebe der Knopf fuer
    immer gesperrt.
    """
    if run is None or run.status != ValuationRunStatus.RUNNING.value:
        return False
    started = run.started_at
    if started is not None and started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    if started is None:
        return False
    return (now - started) < timedelta(minutes=STALE_RUN_MINUTES)


@router.get("/platforms")
async def list_platforms(session: AsyncSession = Depends(get_session)):
    """Get all previously used buy/sell platforms for dropdown auto-complete."""
    result = await session.execute(
        select(InventoryItem.buy_platform)
        .where(InventoryItem.buy_platform.is_not(None))
        .distinct()
    )
    buy_platforms = [r[0] for r in result.all() if r[0]]

    result2 = await session.execute(
        select(InventoryItem.sell_platform)
        .where(InventoryItem.sell_platform.is_not(None))
        .distinct()
    )
    sell_platforms = [r[0] for r in result2.all() if r[0]]

    return sorted(set(buy_platforms + sell_platforms))


async def _product_group_choices(session: AsyncSession) -> list[str]:
    """Warengruppen-Liste: Startliste plus alles bereits Vergebene.

    Gemeinsam fuer /product-groups (Dropdown) und /analyze (KI-Prompt) --
    beide sollen dieselbe Auswahl sehen, keine zwei gepflegten Kopien.
    """
    result = await session.execute(
        select(InventoryItem.product_group).where(InventoryItem.product_group.is_not(None)).distinct()
    )
    stored = {row[0] for row in result.all() if row[0]}
    return sorted(stored | set(PRODUCT_GROUP_SUGGESTIONS))


@router.get("/product-groups")
async def list_product_groups(session: AsyncSession = Depends(get_session)):
    """Warengruppen fuers Dropdown: Startliste plus alles bereits Vergebene."""
    return await _product_group_choices(session)


@router.get("/", response_model=list[InventoryResponse])
async def list_inventory(
    status: str | None = Query(default=None),
    item_type: str | None = Query(default=None),
    product_group: str | None = Query(default=None),
    sort_by: str = Query(default="buy_date"),
    limit: int = Query(default=100, le=500),
    offset: int = 0,
    session: AsyncSession = Depends(get_session),
):
    query = select(InventoryItem)
    if status:
        query = query.where(InventoryItem.status == status)
    else:
        # Ohne expliziten Status-Filter bleiben DRAFT-Entwuerfe unsichtbar --
        # das sind Foto-first-Anlagen, die den Assistenten noch nicht
        # durchlaufen haben und gehoeren nicht neben fertigen Eintraegen.
        # Ein expliziter ?status=DRAFT funktioniert weiterhin (Zweig oben).
        query = query.where(InventoryItem.status != InventoryStatus.DRAFT.value)
    if item_type:
        query = query.where(InventoryItem.item_type == item_type)
    if product_group:
        query = query.where(InventoryItem.product_group == product_group)
    query = query.order_by(InventoryItem.created_at.desc()).offset(offset).limit(limit)
    result = await session.execute(query)
    items = result.scalars().all()
    return [_to_response(item) for item in items]


@router.post("/", response_model=InventoryResponse)
async def add_inventory_item(data: InventoryAdd, session: AsyncSession = Depends(get_session)):
    item = InventoryItem(
        item_type=data.item_type,
        set_number=data.set_number,
        set_name=data.set_name,
        product_group=data.product_group,
        search_query=data.search_query,
        theme=data.theme,
        image_url=data.image_url,
        buy_price=data.buy_price,
        buy_shipping=data.buy_shipping,
        buy_date=data.buy_date,
        buy_platform=data.buy_platform,
        buy_url=data.buy_url,
        reference_url=data.reference_url,
        condition=data.condition,
        quantity=data.quantity,
        notes=data.notes,
        location_box=data.location_box,
        location_slot=data.location_slot,
        storage_location=data.storage_location,
        status=InventoryStatus.HOLDING.value,
    )
    session.add(item)
    if data.item_type == InventoryItemType.LEGO.value:
        await _hydrate_market_snapshot(item, session)
    await session.commit()
    await session.refresh(item)
    logger.info("inventory.added", set_number=data.set_number, buy_price=data.buy_price)
    return _to_response(item)


# Vor den `/{item_id}/...`-Routen deklariert: sonst schluckt der
# Pfadparameter "lookup" und "valuation" als item_id.
@router.get("/lookup", response_model=list[InventoryLookupResponse])
async def lookup_by_set_number(
    set_number: str = Query(min_length=1, max_length=20),
    session: AsyncSession = Depends(get_session),
):
    """Gehaltene Eintraege zu einer Setnummer — Grundlage des Dubletten-Hinweises.

    Nur HOLDING: Verkauftes ist keine Dublette.
    """
    result = await session.execute(
        select(InventoryItem)
        .where(
            InventoryItem.set_number == set_number.strip(),
            InventoryItem.status == InventoryStatus.HOLDING.value,
        )
        .order_by(InventoryItem.buy_date.desc())
    )
    return [
        InventoryLookupResponse(
            id=item.id, set_number=item.set_number, set_name=item.set_name,
            quantity=item.quantity or 1, buy_price=item.buy_price,
            buy_date=item.buy_date, buy_platform=item.buy_platform,
            location_box=item.location_box, location_slot=item.location_slot,
            storage_location=item.storage_location,
        )
        for item in result.scalars().all()
    ]


@router.post("/valuation/run")
async def start_valuation_run(session: AsyncSession = Depends(get_session)):
    """Bewertung von Hand anstossen. Gleichzeitige Klicks starten einen Lauf, die uebrigen bekommen 409."""
    await _lock_valuation_start(session)
    now = datetime.now(UTC)
    latest = (
        await session.execute(
            select(ValuationRun).order_by(ValuationRun.started_at.desc()).limit(1)
        )
    ).scalar_one_or_none()

    if is_run_blocking(latest, now):
        raise HTTPException(
            status_code=409,
            detail={"message": "Es läuft bereits eine Aktualisierung.", "run_id": latest.id},
        )

    if latest is not None and latest.status == ValuationRunStatus.RUNNING.value:
        # Nicht mehr blockierend, aber noch auf "running": der Worker ist
        # gestorben. Ohne diesen Abschluss steht der Lauf fuer immer als
        # laufend in der Statusleiste und der Knopf bleibt gesperrt.
        latest.status = ValuationRunStatus.FAILED.value
        latest.finished_at = now
        latest.error = (
            f"Kein Abschluss nach {STALE_RUN_MINUTES} Minuten — als abgebrochen gewertet"
        )

    run = ValuationRun(
        started_at=now,
        trigger=ValuationTrigger.MANUAL.value,
        status=ValuationRunStatus.RUNNING.value,
    )
    session.add(run)
    await session.commit()
    await session.refresh(run)

    # Der Lauf existiert, bevor er angestossen wird: sonst gaebe es den
    # Zustand "gestartet, aber nirgends sichtbar".
    celery_app.send_task(
        "app.tasks.update_inventory.update_inventory_valuations",
        kwargs={"run_id": run.id},
        queue="analysis",
    )
    logger.info("inventory.valuation_run_started", run_id=run.id)
    return {"run_id": run.id}


@router.get("/valuation/runs", response_model=list[ValuationRunResponse])
async def list_valuation_runs(
    limit: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(ValuationRun).order_by(ValuationRun.started_at.desc()).limit(limit)
    )
    return [ValuationRunResponse.model_validate(run) for run in result.scalars().all()]


@router.get("/valuation/runs/{run_id}", response_model=ValuationRunDetailResponse)
async def get_valuation_run(run_id: int, session: AsyncSession = Depends(get_session)):
    run = await session.get(ValuationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Lauf {run_id} nicht gefunden")
    items = (
        await session.execute(
            select(ValuationRunItem)
            .where(ValuationRunItem.run_id == run_id)
            .order_by(ValuationRunItem.outcome.asc(), ValuationRunItem.set_number.asc())
        )
    ).scalars().all()
    return ValuationRunDetailResponse(
        **ValuationRunResponse.model_validate(run).model_dump(),
        items=[ValuationRunItemResponse.model_validate(i) for i in items],
    )


# Vor den `/{item_id}/...`-Routen deklariert, aus demselben Grund wie
# `/lookup` und `/valuation/*` oben: sonst schluckt der Pfadparameter
# "draft" als item_id.
@router.post("/draft", response_model=InventoryResponse)
async def create_draft_item(session: AsyncSession = Depends(get_session)):
    """Foto-first-Einstieg: leerer Entwurf, den /analyze und /confirm fuellen.

    Raeumt vorher Entwuerfe ab, die seit ueber einem Tag liegen: Wer nach dem
    Upload den Tab schliesst statt abzubrechen, hinterlaesst sonst Zeile und
    Fotos -- unsichtbar, weil Liste und Summary DRAFT ausblenden."""
    cutoff = datetime.now(UTC) - ABANDONED_DRAFT_AGE
    stale = (
        await session.execute(
            select(InventoryItem).where(
                InventoryItem.status == InventoryStatus.DRAFT.value, InventoryItem.created_at < cutoff
            )
        )
    ).scalars().all()
    stale_ids = [old.id for old in stale]
    for old in stale:
        await session.delete(old)

    item = InventoryItem(
        item_type=InventoryItemType.GENERIC.value,
        set_name="Neuer Artikel",
        product_group="Diverses",
        status=InventoryStatus.DRAFT.value,
        buy_date=date.today(),
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    for old_id in stale_ids:
        rmtree(_photo_dir(old_id), ignore_errors=True)
    if stale_ids:
        logger.info("inventory.abandoned_drafts_removed", item_ids=stale_ids)
    logger.info("inventory.draft_created", item_id=item.id)
    return _to_response(item)


@router.post("/{item_id}/photos", response_model=list[InventoryPhotoResponse])
async def upload_inventory_photos(
    item_id: int,
    payload: InventoryPhotoUploadRequest,
    session: AsyncSession = Depends(get_session),
):
    item = await _lock_item(item_id, session)
    uploads = payload.photos or []
    if not uploads:
        raise HTTPException(status_code=400, detail="Keine Fotos übergeben")
    own_count = len(own_photos(item))
    if own_count + len(uploads) > MAX_PHOTOS_PER_ITEM:
        raise HTTPException(
            status_code=400,
            detail=f"Maximal {MAX_PHOTOS_PER_ITEM} Fotos pro Inventar-Eintrag erlaubt",
        )

    photo_dir = _photo_dir(item_id)
    photo_dir.mkdir(parents=True, exist_ok=True)
    written_files: list[Path] = []
    created_photos: list[InventoryPhoto] = []

    try:
        # Das offizielle Bild bleibt hinter den eigenen Fotos.
        official = official_photo(item)
        if official is not None:
            official.sort_order = own_count + len(uploads)
        for offset, upload in enumerate(uploads):
            content_type, raw_bytes = _decode_photo_payload(upload)
            suffix = ALLOWED_IMAGE_TYPES.get(content_type, _guess_suffix(upload.filename))
            stored_filename = f"{uuid4().hex}{suffix}"
            file_path = photo_dir / stored_filename
            file_path.write_bytes(raw_bytes)
            written_files.append(file_path)

            photo = InventoryPhoto(
                filename=stored_filename,
                original_filename=_clean_original_filename(upload.filename),
                content_type=content_type,
                sort_order=own_count + offset,
            )
            item.photos.append(photo)
            created_photos.append(photo)

        _sync_draft_notes(item)  # erst mit eigenem Foto geht das offizielle Bild raus
        await session.commit()
    except Exception:
        await session.rollback()
        for path in written_files:
            path.unlink(missing_ok=True)
        raise

    result = await session.execute(
        select(InventoryPhoto)
        .where(InventoryPhoto.item_id == item_id)
        .order_by(InventoryPhoto.sort_order.asc(), InventoryPhoto.id.asc())
    )
    return [_to_photo_response(photo) for photo in result.scalars().all()]


_CATALOG_STATUS = {CatalogNotConfiguredError: 409, CatalogNotFoundError: 404, CatalogRateLimitedError: 503}


def _sync_draft_notes(item: InventoryItem) -> None:
    """Hinweis auf das offizielle Bild in den Entwuerfen nachziehen. Laufende
    Anzeigen bleiben, wie sie auf der Plattform stehen."""
    for listing in item.listings:
        if listing.status == ListingStatus.DRAFT.value:
            sync_image_note(listing, item)


@router.post("/{item_id}/photos/official", response_model=list[InventoryPhotoResponse])
async def add_official_image(item_id: int, session: AsyncSession = Depends(get_session)):
    """Offizielles Set-Bild als Zusatzbild holen, ein vorhandenes wird ersetzt (#53)."""
    item = await _get_item(item_id, session)
    if item.item_type != InventoryItemType.LEGO.value or not item.set_number:
        raise HTTPException(status_code=400, detail="Ein offizielles Bild gibt es nur für Lego-Sets mit Setnummer")

    catalog = get_catalog()
    try:
        if catalog.is_mock:
            raise CatalogNotConfiguredError(
                "Katalog nicht eingerichtet: REBRICKABLE_API_KEY fehlt (docs/rebrickable.md)"
            )
        content, image = await fetch_official_image(catalog, item.set_number)
    except CatalogError as exc:
        raise HTTPException(status_code=_CATALOG_STATUS.get(type(exc), 502), detail=exc.detail) from exc

    # Der Abruf dauert Sekunden: inzwischen gespeicherte Fotos und Texte mitnehmen.
    item = await _lock_item(item_id, session)
    photo_dir = _photo_dir(item_id)
    photo_dir.mkdir(parents=True, exist_ok=True)
    file_path = photo_dir / f"{uuid4().hex}.jpg"
    photo = official_photo(item)
    replaced = photo_dir / photo.filename if photo is not None else None
    try:
        file_path.write_bytes(content)
        if photo is None:
            photo = InventoryPhoto(kind=PhotoKind.OFFICIAL.value, sort_order=len(item.photos))
            item.photos.append(photo)
        photo.filename = file_path.name
        photo.original_filename = f"{item.set_number}-offiziell.jpg"
        photo.content_type = "image/jpeg"
        photo.source = image.source
        photo.source_url = image.url
        _sync_draft_notes(item)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        file_path.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail="Das offizielle Bild wird gerade schon geladen") from None
    except Exception:
        await session.rollback()
        file_path.unlink(missing_ok=True)
        raise
    if replaced is not None:
        replaced.unlink(missing_ok=True)
    logger.info("inventory.official_image_added", item_id=item_id, source=image.source)
    return [_to_photo_response(p) for p in await _list_photos(item_id, session)]


@router.get("/{item_id}/photos/{photo_id}")
async def get_inventory_photo(
    item_id: int,
    photo_id: int,
    session: AsyncSession = Depends(get_session),
):
    photo = await _get_photo(item_id, photo_id, session)
    file_path = _photo_dir(item_id) / photo.filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Foto-Datei nicht gefunden")

    return FileResponse(
        file_path,
        media_type=photo.content_type or "application/octet-stream",
        filename=photo.original_filename or photo.filename,
    )


@router.delete("/{item_id}/photos/{photo_id}")
async def delete_inventory_photo(
    item_id: int,
    photo_id: int,
    session: AsyncSession = Depends(get_session),
):
    await _lock_item(item_id, session)
    photo = await _get_photo(item_id, photo_id, session)
    file_path = _photo_dir(item_id) / photo.filename
    await session.delete(photo)
    await session.flush()
    await _reindex_photos(item_id, session)
    # Auch ohne eigenes Foto faellt das offizielle Bild aus der Anzeige.
    _sync_draft_notes(await _get_item(item_id, session, fresh=True))
    await session.commit()
    file_path.unlink(missing_ok=True)
    _cleanup_photo_dir(item_id)
    return {"status": "deleted", "id": photo_id}


@router.post("/{item_id}/photos/{photo_id}/make-primary", response_model=list[InventoryPhotoResponse])
async def make_inventory_photo_primary(
    item_id: int,
    photo_id: int,
    session: AsyncSession = Depends(get_session),
):
    photo = await _get_photo(item_id, photo_id, session)
    if is_official(photo):
        raise HTTPException(status_code=400, detail="Das offizielle Bild kann nicht Titelbild sein")
    photos = await _reindex_photos(item_id, session, primary_photo_id=photo_id)
    await session.commit()
    return [_to_photo_response(photo) for photo in photos]


@router.patch("/{item_id}", response_model=InventoryResponse)
async def update_inventory_item(
    item_id: int,
    data: InventoryUpdate,
    session: AsyncSession = Depends(get_session),
):
    item = await _lock_item(item_id, session)
    if item.item_type == InventoryItemType.LEGO.value and "product_group" in data.model_fields_set:
        raise HTTPException(status_code=400, detail="Warengruppe ist bei Lego-Artikeln fest 'Lego'")
    if "quantity" in data.model_fields_set and data.quantity != item.quantity and _has_live_ebay_offer(item):
        # eBay verkauft weiter die eingestellte Menge; der Abgleich haelt den Posten sonst zu frueh
        # fuer ausverkauft und schliesst das Listing, spaetere Bestellungen gingen verloren (#71).
        raise HTTPException(
            status_code=409, detail="Läuft auf eBay — erst das eBay-Angebot beenden, dann die Menge ändern"
        )
    for key, value in data.model_dump(exclude_unset=True).items():
        setattr(item, key, value)
    if item.sku is None:  # angelegt, waehrend beim Deploy noch der alte Code lief
        item.sku = sku_for(item.id)
    if "condition" in data.model_fields_set:
        _sync_draft_notes(item)  # eBay zeigt das offizielle Bild nur bei neuer Ware
    if not await _hydrate_market_snapshot(item, session):
        _recalculate_unrealized_metrics(item)
    await session.commit()
    await session.refresh(item)
    return _to_response(item)


@router.post("/{item_id}/analyze", response_model=AnalyzeResponse)
async def analyze_inventory_item(
    item_id: int,
    data: AnalyzeRequest,
    session: AsyncSession = Depends(get_session),
):
    """KI-Foto-Analyse: fuellt einen Entwurf, reichert ihn optional um einen eBay-Preis an.

    eBay ist hier eine Anreicherung, nicht der Zweck des Aufrufs -- anders als
    bei /revalue geht bei einer toten Quelle der bereits bezahlte KI-Entwurf
    nicht verloren; der Fehler kommt als `ebay_error` mit, der Entwurf bleibt
    nutzbar (siehe AnalyzeResponse.ebay_error).
    """
    item = await _get_item(item_id, session)

    photo_dir = _photo_dir(item.id)
    prepared: list[tuple[bytes, str]] = []
    for photo in own_photos(item)[:4]:
        path = photo_dir / photo.filename
        if not path.exists():
            continue
        try:
            prepared.append(prepare_photo(path, photo.content_type))
        except (OSError, Image.DecompressionBombError):
            # UnidentifiedImageError (Pillow) ist eine OSError-Unterklasse:
            # _decode_photo_payload prueft beim Upload nur Base64/Content-Type/
            # Groesse, nie ob die Bytes wirklich ein Bild ergeben. Eine defekte
            # oder Content-Type-vorgetaeuschte Datei darf die Analyse nicht mit
            # einem rohen 500 abbrechen -- sie wird wie eine fehlende Datei
            # behandelt und uebersprungen. DecompressionBombError (winzige Datei,
            # riesige Pixelzahl) erbt dagegen direkt von Exception.
            logger.warning("inventory.analyze_photo_undecodable", item_id=item.id, photo_id=photo.id)
            continue
    if not prepared:
        raise HTTPException(status_code=400, detail="Bitte zuerst Fotos hochladen")

    product_groups = await _product_group_choices(session)
    try:
        provider = get_provider()
        draft = await provider.analyze_photos(prepared, data.hints, product_groups)
    except AIProviderError as exc:
        raise HTTPException(status_code=503, detail=exc.detail) from exc

    ebay_summary: EbayPriceSummary | None = None
    ebay_error: str | None = None
    try:
        async with EbaySoldScraper() as scraper:
            price = await scraper.get_price_for_query(draft.search_query)
    except (UndecodableResponseError, httpx.HTTPError):
        ebay_error = "eBay ist derzeit nicht erreichbar"
    else:
        if price is not None:
            median = price.median_price if price.median_price is not None else price.price_eur
            ebay_summary = EbayPriceSummary(
                median=round(median, 2),
                sold_count=price.sold_count,
                is_reliable=price.is_reliable,
                source_url=price.source_url,
                source=price.source,
            )

    item.ai_price_min = draft.price_min
    item.ai_price_max = draft.price_max
    item.ai_analysis_at = datetime.now(UTC)
    await session.commit()
    await session.refresh(item)

    logger.info("inventory.analyzed", item_id=item.id, confidence=draft.confidence)
    return AnalyzeResponse(draft=draft, ebay=ebay_summary, ebay_error=ebay_error)


@router.post("/{item_id}/confirm", response_model=InventoryResponse)
async def confirm_draft_item(item_id: int, session: AsyncSession = Depends(get_session)):
    """Schliesst den Foto-first-Entwurf ab: DRAFT -> HOLDING.

    Felder kommen vorher per bestehendem PATCH /{item_id} -- dieser Endpoint
    setzt nur den Status um, sofern der Entwurf ueberhaupt schon bearbeitet
    wurde (set_name ist nicht mehr der Platzhalter).
    """
    item = await _get_item(item_id, session)
    if item.status != InventoryStatus.DRAFT.value:
        raise HTTPException(status_code=400, detail="Nur Entwuerfe koennen bestaetigt werden")
    if item.set_name.strip() in ("", "Neuer Artikel"):
        raise HTTPException(status_code=400, detail="Bitte erst Artikeldaten speichern")

    item.status = InventoryStatus.HOLDING.value
    await session.commit()
    await session.refresh(item)
    logger.info("inventory.confirmed", item_id=item.id)
    return _to_response(item)


@router.post("/{item_id}/revalue", response_model=InventoryResponse)
async def revalue_inventory_item(item_id: int, session: AsyncSession = Depends(get_session)):
    """Manuelle Neubewertung eines GENERIC-Artikels ueber die eBay-Freitextsuche.

    Lego laeuft ueber die automatische Bewertungs-Pipeline (_hydrate_market_snapshot
    / update_inventory_valuations) und hat hier nichts verloren. Eine tote Quelle
    (Bot-Wall/Verbindungsabbruch) ist ausdruecklich kein "nichts gefunden" -- die
    beiden sahen vor Commit e500dfa/b647429 fuer den Aufrufer identisch aus.
    """
    item = await _get_item(item_id, session)
    if item.item_type != InventoryItemType.GENERIC.value:
        raise HTTPException(
            status_code=400,
            detail="Neubewertung ist nur fuer sonstige Artikel verfuegbar — Lego wird automatisch aktualisiert",
        )
    if not (item.search_query or "").strip():
        raise HTTPException(status_code=400, detail="search_query fehlt")

    try:
        async with EbaySoldScraper() as scraper:
            price = await scraper.get_price_for_query(item.search_query)
    except (UndecodableResponseError, httpx.HTTPError) as exc:
        raise HTTPException(status_code=503, detail="eBay ist derzeit nicht erreichbar") from exc

    if price is None:
        raise HTTPException(status_code=404, detail="Keine eBay-Verkaeufe zu dieser Suche gefunden")

    median = price.median_price if price.median_price is not None else price.price_eur
    if price.source != PriceSource.EBAY_SOLD:
        # Aktiv-Fallback: Angebotspreise sind kein Marktwert (Commit fa5e2a3) und
        # landen nicht in current_market_price -- nur als Hinweis fuer den Nutzer.
        raise HTTPException(
            status_code=404,
            detail=(
                f"Keine eBay-Verkaeufe zu dieser Suche gefunden. Aktive Angebote liegen im Median bei "
                f"{median:.0f} € ({price.sold_count} aktive Angebote) — Angebotspreise sind kein "
                "Marktwert, es wurde nichts gespeichert"
            ),
        )
    if not price.is_reliable:
        # Die Freitextsuche filtert keine Titel; ein, zwei Treffer koennen
        # Zubehoer sein. Belastbar ist erst, was get_price_for_query so markiert.
        raise HTTPException(
            status_code=404,
            detail=(
                f"Nur {price.sold_count} eBay-Verkaeufe gefunden (Median {median:.0f} €) — "
                "zu wenig fuer einen Marktwert, es wurde nichts gespeichert"
            ),
        )
    item.current_market_price = round(median, 2)
    item.market_price_updated_at = datetime.now(UTC)
    item.market_price_basis = PriceBasis.EBAY_SOLD
    item.sold_median_price = item.current_market_price
    item.sold_sample_size = price.sold_count
    item.sold_checked_at = item.market_price_updated_at
    _recalculate_unrealized_metrics(item)
    await session.commit()
    await session.refresh(item)
    logger.info("inventory.revalued", item_id=item.id, price=item.current_market_price)
    return _to_response(item)


def close_sold_listing(item, sell_platform: str | None) -> list:
    """Schliesst das Listing der Verkaufsplattform; Rest ist die Loesch-Checkliste."""
    platform_key = (sell_platform or "").strip().upper()
    remaining = []
    for listing in item.listings:
        if listing.status not in OPEN_LISTING_STATUSES:
            continue
        if platform_key and listing.platform == platform_key:
            listing.status = ListingStatus.SOLD.value
        else:
            remaining.append(listing)
    return remaining


def _already_sold(item: InventoryItem, sell_platform: str | None) -> str:
    """Ein zweiter Verkauf ueber einen anderen Kanal ist kein Doppelklick: Ein Kaeufer geht leer aus."""
    booked, wanted = (item.sell_platform or "").strip(), (sell_platform or "").strip()
    if booked and wanted and booked.casefold() != wanted.casefold():
        return f"Doppelt verkauft: schon über {booked} als verkauft eingetragen — einen der Käufer kontaktieren"
    return "Item already sold"


@router.post("/{item_id}/sell", response_model=InventoryResponse)
async def mark_as_sold(
    item_id: int,
    data: SellRequest,
    session: AsyncSession = Depends(get_session),
):
    item = await _lock_item(item_id, session)
    if item.status == InventoryStatus.SOLD.value:
        raise HTTPException(status_code=400, detail=_already_sold(item, data.sell_platform))
    if item.status == InventoryStatus.DRAFT.value:
        raise HTTPException(status_code=400, detail="Entwurf zuerst bestaetigen")

    item.status = InventoryStatus.SOLD.value
    item.sell_price = data.sell_price
    item.sell_date = data.sell_date or date.today()
    item.sell_platform = data.sell_platform
    item.sell_signal_active = False
    request_pick(item)

    remaining_open = close_sold_listing(item, data.sell_platform)
    if remaining_open:
        logger.info(
            "inventory.sold_with_open_listings",
            item_id=item.id,
            platforms=[x.platform for x in remaining_open],
        )

    if item.buy_price is not None:
        sale = calculate_realized_sale(data.sell_price, item.buy_price, item.buy_shipping, item.quantity)
        item.realized_profit = sale.profit
        item.realized_roi_percent = sale.roi_percent

        analysis_match = await _find_matching_analysis(item, session)
        feedback_set = await _ensure_feedback_set(item, analysis_match, session)
        if feedback_set:
            feedback = DealFeedback(
                set_id=feedback_set.id,
                # Summen ueber alle Stuecke, passend zum Gesamterloes in sale_price.
                purchase_price=sale.purchase_price,
                purchase_shipping=sale.purchase_shipping,
                purchase_date=item.buy_date,
                purchase_platform=item.buy_platform or "UNKNOWN",
                sale_price=item.sell_price,
                sale_fees=sale.selling_costs,
                sale_shipping=0.0,
                sale_packaging=0.0,
                sale_date=item.sell_date,
                sale_platform=item.sell_platform,
                predicted_roi=analysis_match.roi_percent if analysis_match else None,
                predicted_risk_score=analysis_match.risk_score if analysis_match else None,
                notes=_build_feedback_notes(item, analysis_match),
            )
            feedback.calculate_outcomes()
            session.add(feedback)
    else:
        item.realized_profit = None
        item.realized_roi_percent = None

    await session.commit()
    # Kein refresh(item): `remaining_open` haelt die Listings fest, ein Refresh liesse
    # deren price_changes verfallen und _to_response liefe in MissingGreenlet (#66).
    logger.info("inventory.sold", set_number=item.set_number, profit=item.realized_profit)
    return _to_response(item)


def _has_live_ebay_offer(item: InventoryItem) -> bool:
    """Laeuft ein ueber die App eingestelltes eBay-Angebot zu diesem Posten?"""
    return any(
        listing.ebay_offer_id and listing.status in (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value)
        for listing in item.listings
    )


@router.post("/{item_id}/split", response_model=InventoryResponse)
async def split_inventory_item(item_id: int, data: SplitRequest, session: AsyncSession = Depends(get_session)):
    """Teilt einen Posten (quantity 3 -> 2+1). Listings bleiben beim Original.

    Kaufpreis und Versand gelten pro Stueck und bleiben auf beiden Teilen gleich.
    """
    item = await _lock_item(item_id, session)
    if item.status == InventoryStatus.SOLD.value:
        raise HTTPException(status_code=400, detail="Verkaufte Artikel lassen sich nicht teilen")
    if _has_live_ebay_offer(item):
        # eBay verkauft sonst weiter die alte Menge, und das abgeteilte Stueck bliebe im Bestand (#63).
        raise HTTPException(status_code=409, detail="Läuft auf eBay — erst das eBay-Angebot beenden, dann teilen")
    quantity = item.quantity or 1
    if not 1 <= data.split_quantity < quantity:
        raise HTTPException(status_code=400, detail=f"split_quantity muss zwischen 1 und {quantity - 1} liegen")

    new_item = InventoryItem(
        item_type=item.item_type,
        set_number=item.set_number,
        set_name=item.set_name,
        product_group=item.product_group,
        search_query=item.search_query,
        theme=item.theme,
        image_url=item.image_url,
        buy_price=item.buy_price,
        buy_shipping=item.buy_shipping or 0.0,
        buy_date=item.buy_date,
        buy_platform=item.buy_platform,
        buy_url=item.buy_url,
        reference_url=item.reference_url,
        condition=item.condition,
        quantity=data.split_quantity,
        notes=item.notes,
        location_box=item.location_box,
        location_slot=item.location_slot,
        storage_location=item.storage_location,
        package_length_cm=item.package_length_cm,
        package_width_cm=item.package_width_cm,
        package_height_cm=item.package_height_cm,
        package_weight_kg=item.package_weight_kg,
        status=item.status,
        current_market_price=item.current_market_price,
        market_price_updated_at=item.market_price_updated_at,
        market_price_basis=item.market_price_basis,
        sold_median_price=item.sold_median_price,
        sold_sample_size=item.sold_sample_size,
        sold_checked_at=item.sold_checked_at,
        sell_signal_active=False,
        sell_signal_reason=None,
        sell_price=None,
        sell_date=None,
        sell_platform=None,
        realized_profit=None,
        realized_roi_percent=None,
    )
    session.add(new_item)
    await session.flush()

    try:
        for payload in copy_item_photos(item.photos, _photo_dir(item.id), _photo_dir(new_item.id)):
            session.add(InventoryPhoto(item_id=new_item.id, **payload))

        item.quantity = quantity - data.split_quantity
        _recalculate_unrealized_metrics(new_item)
        _recalculate_unrealized_metrics(item)
        await session.commit()
    except Exception:
        await session.rollback()
        rmtree(_photo_dir(new_item.id), ignore_errors=True)
        raise

    await session.refresh(new_item)
    logger.info("inventory.split", source=item.id, new=new_item.id, split=data.split_quantity)
    return _to_response(new_item)


@router.delete("/{item_id}")
async def delete_inventory_item(item_id: int, session: AsyncSession = Depends(get_session)):
    item = await _lock_item(item_id, session)
    if _has_live_ebay_offer(item):
        # Ohne Zeile koennte der Verkaufsabgleich einen Kauf nicht mehr zuordnen.
        raise HTTPException(status_code=409, detail="Läuft auf eBay — erst das eBay-Angebot beenden, dann löschen")
    await session.delete(item)
    await session.commit()
    photo_dir = _photo_dir(item_id)
    if photo_dir.exists():
        rmtree(photo_dir, ignore_errors=True)
    return {"status": "deleted", "id": item_id}


@router.get("/summary", response_model=PortfolioSummary)
async def portfolio_summary(session: AsyncSession = Depends(get_session)):
    result = await session.execute(select(InventoryItem))
    items = result.scalars().all()
    items = [i for i in items if i.status != InventoryStatus.DRAFT.value]

    holding = [i for i in items if i.status == InventoryStatus.HOLDING.value]
    sold = [i for i in items if i.status == InventoryStatus.SOLD.value]
    now = datetime.now(UTC)

    priced_holding = [i for i in holding if i.buy_price is not None]
    # Kaufkosten und Marktwert gelten pro Stueck, die Summen fuer den ganzen Bestand.
    total_invested = sum((i.buy_price + (i.buy_shipping or 0)) * (i.quantity or 1) for i in priced_holding)
    current_value = sum(
        (
            i.current_market_price
            if i.current_market_price is not None
            else (i.buy_price + (i.buy_shipping or 0)) if i.buy_price is not None else 0
        )
        * (i.quantity or 1)
        for i in holding
    )
    unrealized = current_value - total_invested - sum(
        (i.current_market_price or 0) * (i.quantity or 1) for i in holding if i.buy_price is None
    )

    return PortfolioSummary(
        total_items=len(items),
        holding_items=len(holding),
        sold_items=len(sold),
        total_invested=round(total_invested, 2),
        current_value=round(current_value, 2),
        unrealized_profit=round(unrealized, 2),
        unrealized_roi_percent=round((unrealized / total_invested) * 100, 1) if total_invested > 0 else 0,
        total_realized_profit=round(sum(i.realized_profit or 0 for i in sold), 2),
        sell_signals_active=sum(1 for i in holding if i.sell_signal_active),
        stale_market_values=sum(1 for i in holding if _market_price_stale(i, now)),
        **lego_listing_counts(items),
    )


def _ebay_tracking_listing_id(item: InventoryItem) -> int | None:
    """Das juengste API-Angebot, wenn der Posten auf eBay verkauft ist. Auch ein
    beendetes: Taucht die Bestellung erst danach auf, traegt Sebastian den Verkauf von Hand ein."""
    if (item.sell_platform or "").strip().casefold() != "ebay":
        return None
    closed = (ListingStatus.SOLD.value, ListingStatus.ENDED.value)
    return max((x.id for x in item.listings if x.status in closed and is_api_listing(x)), default=None)


@router.get("/history", response_model=list[SoldItemResponse])
async def inventory_history(session: AsyncSession = Depends(get_session)):
    result = await session.execute(
        select(InventoryItem)
        .where(InventoryItem.status == InventoryStatus.SOLD.value)
        .order_by(InventoryItem.sell_date.desc())
    )
    return [
        SoldItemResponse(
            **_to_response(item).model_dump(), ebay_tracking_listing_id=_ebay_tracking_listing_id(item)
        )
        for item in result.scalars().all()
    ]


async def _find_matching_analysis(
    item: InventoryItem,
    session: AsyncSession,
) -> AnalysisHistoryEntry | None:
    result = await session.execute(
        select(AnalysisHistoryEntry)
        .where(AnalysisHistoryEntry.set_number == item.set_number)
        .order_by(AnalysisHistoryEntry.analyzed_at.desc(), AnalysisHistoryEntry.id.desc())
        .limit(25)
    )
    candidates = list(result.scalars().all())
    if not candidates:
        return None

    def score(entry: AnalysisHistoryEntry) -> float:
        total = 0.0
        if item.buy_url and entry.source_url == item.buy_url:
            total += 100.0

        total += max(0.0, 25.0 - abs((entry.offer_price or 0.0) - item.buy_price))

        if item.buy_date and entry.analyzed_at:
            day_delta = abs((entry.analyzed_at.date() - item.buy_date).days)
            total += max(0.0, 15.0 - min(day_delta, 15))

        return total

    best = max(candidates, key=score)
    return best if score(best) > 0 else None


async def _hydrate_market_snapshot(item: InventoryItem, session: AsyncSession) -> bool:
    if item.set_number is None:
        return False

    market_price: float | None = None
    updated_at: datetime | None = None
    basis: str | None = None

    set_result = await session.execute(
        select(LegoSet.current_market_price, LegoSet.market_price_updated_at).where(
            LegoSet.set_number == item.set_number
        )
    )
    set_snapshot = set_result.one_or_none()
    if set_snapshot and set_snapshot[0] and set_snapshot[0] > 0:
        market_price, updated_at = set_snapshot
        # LegoSet.current_market_price speichert nur belastbare Konsenswerte.
        basis = PriceBasis.CONSENSUS
    else:
        history_result = await session.execute(
            select(AnalysisHistoryEntry.market_price, AnalysisHistoryEntry.analyzed_at)
            .where(AnalysisHistoryEntry.set_number == item.set_number)
            .order_by(AnalysisHistoryEntry.analyzed_at.desc(), AnalysisHistoryEntry.id.desc())
            .limit(1)
        )
        history_snapshot = history_result.one_or_none()
        if history_snapshot and history_snapshot[0] and history_snapshot[0] > 0:
            market_price, updated_at = history_snapshot

    if market_price is None:
        return False

    item.current_market_price = round(market_price, 2)
    item.market_price_updated_at = updated_at
    # Aus der Analyse-Historie: ungeprueft, Herkunft unbekannt -> keine Farbe.
    item.market_price_basis = basis
    _recalculate_unrealized_metrics(item)
    return True


def _recalculate_unrealized_metrics(item: InventoryItem) -> None:
    if item.current_market_price is None or item.buy_price is None:
        item.unrealized_profit = None
        item.unrealized_roi_percent = None
        return

    total_invested = item.buy_price + (item.buy_shipping or 0)
    item.unrealized_profit = round(item.current_market_price - total_invested, 2)
    item.unrealized_roi_percent = (
        round(((item.current_market_price - total_invested) / total_invested) * 100, 1)
        if total_invested > 0
        else 0
    )


async def _ensure_feedback_set(
    item: InventoryItem,
    analysis_match: AnalysisHistoryEntry | None,
    session: AsyncSession,
) -> LegoSet | None:
    result = await session.execute(
        select(LegoSet).where(LegoSet.set_number == item.set_number)
    )
    lego_set = result.scalar_one_or_none()
    if lego_set:
        return lego_set

    if not analysis_match:
        return None

    lego_set = LegoSet(
        set_number=item.set_number,
        set_name=analysis_match.set_name or item.set_name,
        theme=analysis_match.theme or item.theme or "Unknown",
        release_year=analysis_match.release_year or date.today().year,
        uvp_eur=analysis_match.uvp,
        category=analysis_match.category,
        current_market_price=analysis_match.market_price,
        eol_status="UNKNOWN",
        image_url=None,
    )
    session.add(lego_set)
    await session.flush()
    return lego_set


def _build_feedback_notes(
    item: InventoryItem,
    analysis_match: AnalysisHistoryEntry | None,
) -> str | None:
    notes: list[str] = []
    if item.notes:
        notes.append(item.notes)
    if analysis_match:
        notes.append(
            f"Auto-Feedback aus Check #{analysis_match.id}: {analysis_match.recommendation}"
        )
        if analysis_match.source_url:
            notes.append(f"Quelle: {analysis_match.source_url}")
    return " | ".join(notes) if notes else None


async def _get_item(item_id: int, session: AsyncSession, *, fresh: bool = False) -> InventoryItem:
    """`fresh` ueberschreibt schon geladene Werte samt Fotos und Listings."""
    result = await session.execute(
        select(InventoryItem).where(InventoryItem.id == item_id).execution_options(populate_existing=fresh)
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail=f"Inventory item {item_id} not found")
    return item


async def _lock_item(item_id: int, session: AsyncSession) -> InventoryItem:
    """Fuer Routen, die Status, Menge oder Fotos pruefen und dann schreiben."""
    item = await lock_item(session, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Inventory item {item_id} not found")
    return item


async def _get_photo(item_id: int, photo_id: int, session: AsyncSession) -> InventoryPhoto:
    result = await session.execute(
        select(InventoryPhoto).where(
            InventoryPhoto.id == photo_id,
            InventoryPhoto.item_id == item_id,
        )
    )
    photo = result.scalar_one_or_none()
    if not photo:
        raise HTTPException(status_code=404, detail="Foto nicht gefunden")
    return photo


def _decode_photo_payload(upload: InventoryPhotoUpload) -> tuple[str, bytes]:
    if "," not in upload.data_url:
        raise HTTPException(status_code=400, detail=f"Ungültiges Fotoformat für {upload.filename}")

    header, encoded = upload.data_url.split(",", 1)
    content_type = upload.content_type or header.removeprefix("data:").removesuffix(";base64")
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail=f"Nicht unterstützter Bildtyp: {content_type}")

    try:
        raw_bytes = b64decode(encoded, validate=True)
    except BinasciiError as exc:
        raise HTTPException(status_code=400, detail=f"Foto konnte nicht dekodiert werden: {upload.filename}") from exc

    if len(raw_bytes) > MAX_PHOTO_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"Foto {upload.filename} ist zu groß (max. {MAX_PHOTO_BYTES // (1024 * 1024)} MB)",
        )

    return content_type, raw_bytes


def _clean_original_filename(filename: str) -> str:
    name = Path(filename or "foto").name.strip()
    return name[:120] or "foto"


def _guess_suffix(filename: str) -> str:
    suffix = Path(filename or "").suffix.lower()
    return suffix if suffix else ".jpg"


def _photo_dir(item_id: int) -> Path:
    return PHOTO_STORAGE_ROOT / str(item_id)


def _cleanup_photo_dir(item_id: int) -> None:
    photo_dir = _photo_dir(item_id)
    if photo_dir.exists() and not any(photo_dir.iterdir()):
        photo_dir.rmdir()


def copy_item_photos(photos, source_dir: Path, target_dir: Path) -> list[dict]:
    """Kopiert Foto-Dateien fuer einen geteilten Posten; fehlende Dateien werden uebersprungen."""
    copied: list[dict] = []
    for photo in photos:
        source = source_dir / photo.filename
        if not source.exists():
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        new_name = f"{uuid4().hex}{Path(photo.filename).suffix}"
        copy2(source, target_dir / new_name)
        copied.append(
            {
                "filename": new_name,
                "original_filename": photo.original_filename,
                "content_type": photo.content_type,
                "sort_order": photo.sort_order,
                "kind": photo.kind,
                "source": photo.source,
                "source_url": photo.source_url,
            }
        )
    return copied


async def _reindex_photos(
    item_id: int,
    session: AsyncSession,
    primary_photo_id: int | None = None,
) -> list[InventoryPhoto]:
    photos = await _list_photos(item_id, session)
    photos.sort(key=lambda p: (is_official(p), p.id != primary_photo_id, p.sort_order, p.id))
    for index, photo in enumerate(photos):
        photo.sort_order = index
    return photos


async def _list_photos(item_id: int, session: AsyncSession) -> list[InventoryPhoto]:
    result = await session.execute(
        select(InventoryPhoto)
        .where(InventoryPhoto.item_id == item_id)
        .order_by(InventoryPhoto.sort_order.asc(), InventoryPhoto.id.asc())
    )
    return list(result.scalars().all())


def _to_photo_response(photo: InventoryPhoto) -> InventoryPhotoResponse:
    return InventoryPhotoResponse(
        id=photo.id,
        original_filename=photo.original_filename,
        content_type=photo.content_type,
        created_at=photo.created_at,
        kind=photo.kind,
        source=photo.source,
    )


def _market_price_stale(item: InventoryItem, now: datetime) -> bool:
    return item.current_market_price is not None and is_market_price_stale(
        item.market_price_updated_at, now
    )


def _to_response(item: InventoryItem) -> InventoryResponse:
    has_buy_price = item.buy_price is not None
    total_invested = round(item.buy_price + (item.buy_shipping or 0), 2) if has_buy_price else None
    holding_days = (date.today() - item.buy_date).days if item.buy_date else 0

    return InventoryResponse(
        id=item.id,
        set_number=item.set_number,
        set_name=item.set_name,
        theme=item.theme,
        image_url=item.image_url,
        item_type=item.item_type,
        product_group=item.product_group,
        search_query=item.search_query,
        ai_price_min=item.ai_price_min,
        ai_price_max=item.ai_price_max,
        ai_analysis_at=item.ai_analysis_at,
        buy_price=item.buy_price,
        buy_shipping=item.buy_shipping or 0,
        total_invested=total_invested,
        buy_date=item.buy_date,
        buy_platform=item.buy_platform,
        buy_url=item.buy_url,
        reference_url=item.reference_url,
        condition=item.condition,
        quantity=item.quantity or 1,
        notes=item.notes,
        sku=item.sku,
        location_box=item.location_box,
        location_slot=item.location_slot,
        storage_location=item.storage_location,
        photos=[_to_photo_response(photo) for photo in item.photos],
        listings=open_listing_responses(item),
        current_market_price=item.current_market_price,
        market_price_basis=item.market_price_basis,
        market_price_updated_at=item.market_price_updated_at,
        market_price_stale=_market_price_stale(item, datetime.now(UTC)),
        unrealized_profit=item.unrealized_profit,
        unrealized_roi_percent=item.unrealized_roi_percent,
        sell_signal_active=item.sell_signal_active,
        sell_signal_reason=item.sell_signal_reason,
        status=item.status,
        sell_price=item.sell_price,
        sell_date=item.sell_date,
        sell_platform=item.sell_platform,
        realized_profit=item.realized_profit,
        realized_roi_percent=item.realized_roi_percent,
        holding_days=holding_days,
        created_at=item.created_at,
    )
