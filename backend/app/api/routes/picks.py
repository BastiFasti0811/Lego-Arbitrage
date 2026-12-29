"""Pickzeilen verkaufter Posten, Regeln in app.services.picking."""

from datetime import date

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import get_session
from app.models.inventory import InventoryItem
from app.services.picking import PickError, mark_shipped, open_picks_query

logger = structlog.get_logger()
# Gemountet unter /api/inventory.
router = APIRouter()


class PickResponse(BaseModel):
    id: int
    sku: str | None
    set_number: str | None
    set_name: str
    quantity: int
    location_box: str | None
    location_slot: str | None
    # Alter Freitext, solange keine Kiste eingetragen ist.
    storage_location: str | None
    sell_platform: str | None
    sell_date: date | None

    model_config = {"from_attributes": True}


@router.get("/picks", response_model=list[PickResponse])
async def list_picks(session: AsyncSession = Depends(get_session)):
    """Verkauft, aber noch nicht verschickt; aeltester Verkauf zuerst."""
    return (await session.execute(open_picks_query())).scalars().all()


@router.post("/{item_id}/ship")
async def ship_item(item_id: int, session: AsyncSession = Depends(get_session)):
    """Verschickt oder uebergeben: Pickzeile schliessen, Lagerplatz freigeben."""
    item = (await session.execute(select(InventoryItem).where(InventoryItem.id == item_id))).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail=f"Inventory item {item_id} not found")
    freed = (item.location_box, item.location_slot)
    try:
        mark_shipped(item)
    except PickError as exc:
        raise HTTPException(status_code=400, detail=exc.detail) from exc
    await session.commit()
    logger.info("inventory.shipped", item_id=item_id, sku=item.sku, freed_box=freed[0], freed_slot=freed[1])
    return {"status": "shipped", "id": item_id}
