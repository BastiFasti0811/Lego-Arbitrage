"""Versandvergleich und Preistabelle (#52, docs/versand.md)."""

from datetime import date
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.shipping import Carrier, Comparison, Parcel, Tariff, check_table, compare, packed
from app.models import get_session
from app.models.inventory import InventoryItem
from app.models.listing import ListingPlatform
from app.services.listing_rules import cost_floor, default_min_price
from app.services.pricing_rules import load_rules
from app.services.shipping import SET_BOXES, ParcelSource, resolve_parcel, today
from app.services.shipping_tariffs import load_tariffs, reset_tariffs, save_tariffs

logger = structlog.get_logger()
router = APIRouter()

Centimeters = Annotated[float, Field(gt=0, le=300, allow_inf_nan=False)]
Kilograms = Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)]
Euros = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]


class ParcelResponse(BaseModel):
    length_cm: float
    width_cm: float
    height_cm: float
    weight_kg: float

    model_config = {"from_attributes": True}


class UnavailableCarrier(BaseModel):
    carrier: Carrier
    reason: str


class ComparisonResponse(BaseModel):
    day: date  # Tag, fuer den die Tarife gelten
    parcel: ParcelResponse
    options: list[Tariff]
    recommended: list[Tariff]
    unavailable: list[UnavailableCarrier]
    liability_short: bool
    cost: float | None
    kleinanzeigen: list[Tariff]  # ueber Kleinanzeigen, Kaeufer zahlt
    kleinanzeigen_pick: Tariff | None  # guenstigste davon mit genug Haftung fuer den Artikelwert


class ExampleResponse(BaseModel):
    set_number: str
    set_name: str
    box: ParcelResponse
    source_url: str
    checked_on: date
    comparison: ComparisonResponse


class ItemShippingResponse(BaseModel):
    source: ParcelSource | None  # None: keine Masse bekannt
    source_url: str | None = None
    comparison: ComparisonResponse | None = None
    # Vorschlag fuer die Schmerzgrenze je Plattform, None ohne Einkaufspreis.
    min_price: dict[ListingPlatform, float | None] = {}


class ParcelUpdate(BaseModel):
    """Alle vier Werte, oder alle null: dann gelten wieder die Katalogmasse."""

    length_cm: Centimeters | None
    width_cm: Centimeters | None
    height_cm: Centimeters | None
    weight_kg: Kilograms | None

    @model_validator(mode="after")
    def _all_or_none(self):
        values = (self.length_cm, self.width_cm, self.height_cm, self.weight_kg)
        if any(value is None for value in values) and any(value is not None for value in values):
            raise ValueError("Länge, Breite, Höhe und Gewicht bitte zusammen angeben")
        return self


class TariffTable(BaseModel):
    tariffs: list[Tariff] = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def _no_overlap(self):
        check_table(self.tariffs)
        return self


class TariffTableResponse(BaseModel):
    tariffs: list[Tariff]
    customized: bool  # in der App bearbeitet, sonst die Vorgabe aus dem Code


def _to_response(parcel: Parcel, comparison: Comparison, day: date) -> ComparisonResponse:
    return ComparisonResponse(
        day=day,
        parcel=ParcelResponse.model_validate(parcel),
        options=comparison.options,
        recommended=comparison.recommended,
        unavailable=[UnavailableCarrier(carrier=c, reason=reason) for c, reason in comparison.unavailable.items()],
        liability_short=comparison.liability_short,
        cost=comparison.cost,
        kleinanzeigen=comparison.kleinanzeigen,
        kleinanzeigen_pick=comparison.kleinanzeigen_pick,
    )


async def _compare(session: AsyncSession, parcel: Parcel, value: float | None) -> ComparisonResponse:
    tariffs, _ = await load_tariffs(session)
    day = today()
    return _to_response(parcel, compare(tariffs, parcel, day, value), day)


@router.get("/tariffs", response_model=TariffTableResponse)
async def get_tariffs(session: AsyncSession = Depends(get_session)):
    tariffs, customized = await load_tariffs(session)
    return TariffTableResponse(tariffs=tariffs, customized=customized)


@router.put("/tariffs", response_model=TariffTableResponse)
async def put_tariffs(data: TariffTable, session: AsyncSession = Depends(get_session)):
    """Ganze Tabelle ersetzen."""
    await save_tariffs(session, data.tariffs)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Die Tabelle wird gerade schon gespeichert") from None
    logger.info("shipping.tariffs_saved", rows=len(data.tariffs))
    return TariffTableResponse(tariffs=data.tariffs, customized=True)


@router.delete("/tariffs", response_model=TariffTableResponse)
async def delete_tariffs(session: AsyncSession = Depends(get_session)):
    """Bearbeitung verwerfen, es gilt wieder die Vorgabe aus dem Code."""
    await reset_tariffs(session)
    await session.commit()
    logger.info("shipping.tariffs_reset")
    return await get_tariffs(session)


@router.get("/compare", response_model=ComparisonResponse)
async def compare_dimensions(
    length_cm: Annotated[Centimeters, Query()],
    width_cm: Annotated[Centimeters, Query()],
    height_cm: Annotated[Centimeters, Query()],
    weight_kg: Annotated[Kilograms, Query()],
    value_eur: Annotated[Euros | None, Query()] = None,
    session: AsyncSession = Depends(get_session),
):
    return await _compare(session, Parcel(length_cm, width_cm, height_cm, weight_kg), value_eur)


@router.get("/examples", response_model=list[ExampleResponse])
async def list_examples(session: AsyncSession = Depends(get_session)):
    """Vergleich fuer die drei Beispielsets, mit Umkarton gerechnet."""
    return [
        ExampleResponse(
            set_number=number,
            set_name=known.name,
            box=ParcelResponse.model_validate(known.box),
            source_url=known.source_url,
            checked_on=known.checked_on,
            comparison=await _compare(session, packed(known.box), None),
        )
        for number, known in SET_BOXES.items()
    ]


async def _get_item(item_id: int, session: AsyncSession) -> InventoryItem:
    item = (await session.execute(select(InventoryItem).where(InventoryItem.id == item_id))).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Artikel nicht gefunden")
    return item


async def _item_response(item: InventoryItem, value: float | None, session: AsyncSession) -> ItemShippingResponse:
    resolved = await resolve_parcel(session, item)
    comparison = await _compare(session, resolved.parcel, value) if resolved else None
    rules = await load_rules(session)
    floors = {p: cost_floor(item, p.value, comparison.cost if comparison else None, rules) for p in ListingPlatform}
    return ItemShippingResponse(
        source=resolved.source if resolved else None,
        source_url=resolved.source_url if resolved else None,
        comparison=comparison,
        min_price={p: default_min_price(value, floor) if value else floor for p, floor in floors.items()},
    )


@router.get("/items/{item_id}", response_model=ItemShippingResponse)
async def get_item_shipping(
    item_id: int,
    value_eur: Annotated[Euros | None, Query()] = None,
    session: AsyncSession = Depends(get_session),
):
    return await _item_response(await _get_item(item_id, session), value_eur, session)


@router.put("/items/{item_id}/parcel", response_model=ItemShippingResponse)
async def put_item_parcel(item_id: int, data: ParcelUpdate, session: AsyncSession = Depends(get_session)):
    item = await _get_item(item_id, session)
    item.package_length_cm = data.length_cm
    item.package_width_cm = data.width_cm
    item.package_height_cm = data.height_cm
    item.package_weight_kg = data.weight_kg
    await session.commit()
    return await _item_response(item, None, session)
