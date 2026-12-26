"""Versandvergleich je Posten (#52): Paketmasse finden, Tarife vergleichen.

Woher die Masse kommen, in dieser Reihenfolge: von Hand am Posten, aus
`lego_sets`, aus der kleinen Schachtel-Tabelle unten. Handmasse sind das
fertige Paket; Katalogmasse sind die Set-Schachtel, dazu kommt der Umkarton.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.shipping import Comparison, Parcel, compare, packed, parse_dimensions
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import ListingStatus
from app.models.set import LegoSet
from app.services.shipping_tariffs import load_tariffs

BERLIN = ZoneInfo("Europe/Berlin")


class ParcelSource(StrEnum):
    MANUAL = "MANUAL"
    CATALOG = "CATALOG"


@dataclass(frozen=True)
class SetBox:
    name: str
    box: Parcel
    source_url: str
    checked_on: date


@dataclass(frozen=True)
class ResolvedParcel:
    parcel: Parcel
    source: ParcelSource
    source_url: str | None = None


def _bricklink(number: str, name: str, length: float, width: float, height: float, weight: float) -> SetBox:
    return SetBox(
        name=name,
        box=Parcel(length, width, height, weight),
        source_url=f"https://www.bricklink.com/v2/catalog/catalogitem.page?S={number}-1",
        checked_on=date(2026, 12, 25),
    )


# Rebrickable liefert weder Masse noch Gewicht. Dieselben drei Sets wie im Katalog-Mock,
# zugleich die Beispiele auf der Versandseite.
SET_BOXES: dict[str, SetBox] = {
    "75251": _bricklink("75251", "Darth Vader's Castle", 47.5, 37.5, 9, 1.845),
    "42055": _bricklink("42055", "Bucket Wheel Excavator", 58.2, 48, 17, 5.858),
    "75192": _bricklink("75192", "Millennium Falcon", 54, 45, 39, 13.15),
}


def today() -> date:
    return datetime.now(UTC).astimezone(BERLIN).date()


def manual_parcel(item: InventoryItem) -> Parcel | None:
    values = (item.package_length_cm, item.package_width_cm, item.package_height_cm, item.package_weight_kg)
    return None if any(value is None for value in values) else Parcel(*values)


async def resolve_parcel(session: AsyncSession, item: InventoryItem) -> ResolvedParcel | None:
    manual = manual_parcel(item)
    if manual is not None:
        return ResolvedParcel(manual, ParcelSource.MANUAL)
    number = (item.set_number or "").strip().removesuffix("-1")
    if not number:
        return None
    query = select(LegoSet.box_dimensions, LegoSet.weight_kg).where(LegoSet.set_number == number)
    row = (await session.execute(query)).one_or_none()
    if row is not None and row.weight_kg and (dimensions := parse_dimensions(row.box_dimensions)):
        return ResolvedParcel(packed(Parcel(*dimensions, row.weight_kg)), ParcelSource.CATALOG)
    known = SET_BOXES.get(number)
    if known is None:
        return None
    return ResolvedParcel(packed(known.box), ParcelSource.CATALOG, known.source_url)


async def compare_parcel(session: AsyncSession, parcel: Parcel, value_eur: float | None = None) -> Comparison:
    tariffs, _ = await load_tariffs(session)
    return compare(tariffs, parcel, today(), value_eur)


async def shipping_cost_for(session: AsyncSession, item: InventoryItem, price: float | None) -> float | None:
    """Versandpreis fuer die Schmerzgrenze, None ohne Masse oder ohne passenden Tarif."""
    resolved = await resolve_parcel(session, item)
    if resolved is None:
        return None
    return (await compare_parcel(session, resolved.parcel, price)).cost


async def shipping_costs_for_active(session: AsyncSession, items) -> dict[int, float | None]:
    """Versandpreis je aktivem Listing (Listing-ID -> EUR). Ohne Einkaufspreis gibt
    es keine Kosten-Untergrenze, diese Posten fehlen deshalb."""
    return {
        listing.id: await shipping_cost_for(session, item, listing.current_price)
        for item in items
        if item.status == InventoryStatus.HOLDING.value and item.buy_price is not None
        for listing in item.listings
        if listing.status == ListingStatus.ACTIVE.value
    }
