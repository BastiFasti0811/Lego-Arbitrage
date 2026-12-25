"""Katalog-Anbindung (#53): ob der echte Katalog eingerichtet ist."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.services.catalog import get_catalog

router = APIRouter()


class CatalogStatusResponse(BaseModel):
    configured: bool


@router.get("/status", response_model=CatalogStatusResponse)
async def catalog_status():
    """Ohne Key laeuft nur der Mock, die App zeigt dann keinen Knopf."""
    return CatalogStatusResponse(configured=not get_catalog().is_mock)
