"""Verkaufs-Cockpit im Inventar-Kopf, Quelle: app.services.sales_cockpit.

Eigener Endpunkt statt Erweiterung von /api/goals/progress: der Zielzaehler
speist auch Montags-Digest und Laufprotokoll und bleibt unveraendert.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import get_session
from app.services.sales_cockpit import SalesCockpit, load_cockpit

# Gemountet unter /api/inventory.
router = APIRouter()


class PostingTaskResponse(BaseModel):
    listing_id: int
    item_id: int
    title: str
    price: float | None
    missing: list[str]


class CandidateResponse(BaseModel):
    item_id: int
    set_number: str | None
    set_name: str
    suggested_price: float
    photo_count: int
    location: str | None


class SalesCockpitResponse(BaseModel):
    lego_holding: int
    lego_without_photo: int
    without_location: int
    drafts_ready: int
    posting_tasks: list[PostingTaskResponse]
    candidates: list[CandidateResponse]


def to_response(cockpit: SalesCockpit) -> SalesCockpitResponse:
    return SalesCockpitResponse(
        lego_holding=cockpit.lego_holding,
        lego_without_photo=cockpit.lego_without_photo,
        without_location=cockpit.without_location,
        drafts_ready=cockpit.drafts_ready,
        posting_tasks=[PostingTaskResponse(**vars(t)) for t in cockpit.posting_tasks],
        candidates=[CandidateResponse(**vars(c)) for c in cockpit.candidates],
    )


@router.get("/cockpit", response_model=SalesCockpitResponse)
async def sales_cockpit(session: AsyncSession = Depends(get_session)) -> SalesCockpitResponse:
    """Ohne Foto, Entwuerfe bereit, Aufgaben "Anzeige einstellen", die naechsten drei Kandidaten."""
    return to_response(await load_cockpit(session))
