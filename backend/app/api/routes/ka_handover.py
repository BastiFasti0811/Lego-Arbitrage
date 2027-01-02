"""Uebergabepaket je Kleinanzeigen-Entwurf (ADR 0002): ansehen und als ZIP laden.

Eingestellt wird von Hand; danach traegt `.../activate` die Anzeigen-URL ein.
"""

import asyncio

import structlog
from fastapi import APIRouter, Depends, HTTPException, Response
from PIL import UnidentifiedImageError
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.listings import PHOTO_STORAGE_ROOT
from app.models import get_session
from app.models.inventory import InventoryItem
from app.models.listing import Listing
from app.services.ka_handover import Handover, build_handover, build_zip, handover_filename
from app.services.listing_photos import PhotoTooLargeError
from app.services.listing_prepare import ListingPrepareError
from app.services.pricing_rules import load_rules

logger = structlog.get_logger()
# Gemountet unter /api/inventory.
router = APIRouter()


class HandoverResponse(BaseModel):
    listing_id: int
    item_id: int
    title: str
    body: str
    price: int
    price_type: str
    condition: str | None
    category: str | None
    photo_count: int
    create_url: str
    missing: list[str]


async def _load(item_id: int, listing_id: int, session: AsyncSession) -> tuple[Handover, InventoryItem]:
    result = await session.execute(select(Listing).where(Listing.id == listing_id, Listing.item_id == item_id))
    listing = result.scalar_one_or_none()
    if listing is None:
        raise HTTPException(status_code=404, detail="Listing nicht gefunden")
    item = (await session.execute(select(InventoryItem).where(InventoryItem.id == item_id))).scalar_one()
    rules = await load_rules(session)
    try:
        return build_handover(listing, item, rules.sales_mode), item
    except ListingPrepareError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc


@router.get("/{item_id}/listings/{listing_id}/handover", response_model=HandoverResponse)
async def get_handover(item_id: int, listing_id: int, session: AsyncSession = Depends(get_session)):
    handover, _ = await _load(item_id, listing_id, session)
    return HandoverResponse(**vars(handover))


@router.get("/{item_id}/listings/{listing_id}/handover.zip")
async def download_handover(item_id: int, listing_id: int, session: AsyncSession = Depends(get_session)):
    handover, item = await _load(item_id, listing_id, session)
    try:
        content = await asyncio.to_thread(build_zip, handover, item, PHOTO_STORAGE_ROOT)
    except PhotoTooLargeError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    except (OSError, UnidentifiedImageError) as exc:
        logger.warning("ka_handover.photo_failed", item_id=item_id, listing_id=listing_id, error=str(exc))
        raise HTTPException(status_code=422, detail="Ein Foto lässt sich nicht lesen, Fotos am Posten prüfen") from exc
    logger.info("ka_handover.downloaded", item_id=item_id, listing_id=listing_id, missing=len(handover.missing))
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{handover_filename(handover)}"',
            "Cache-Control": "no-store",
        },
    )
