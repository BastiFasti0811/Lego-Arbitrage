"""Pickzeile nach dem Verkauf: was aus welcher Kiste zu holen ist.

Offen ist sie vom Verkauf (`pick_requested_at`) bis zum Versand (`shipped_at`).
Mit dem Versand wird der Lagerplatz frei. Posten, die vor Einfuehrung der
Pickzeile verkauft wurden, haben kein `pick_requested_at` und tauchen nie auf.
Kein Commit hier, das macht der Aufrufer.
"""

from datetime import UTC, datetime

from sqlalchemy import select

from app.domain.stock_location import location_label
from app.models.inventory import InventoryItem, InventoryStatus


class PickError(Exception):
    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def request_pick(item: InventoryItem, now: datetime | None = None) -> None:
    item.pick_requested_at = now or datetime.now(UTC)
    item.shipped_at = None


def mark_shipped(item: InventoryItem, now: datetime | None = None) -> None:
    if item.status != InventoryStatus.SOLD.value or item.pick_requested_at is None:
        raise PickError("Für diesen Posten gibt es keine Pickzeile")
    if item.shipped_at is not None:
        raise PickError("Schon als verschickt markiert")
    item.shipped_at = now or datetime.now(UTC)
    item.location_box = None
    item.location_slot = None
    item.storage_location = None


def pick_text(item: InventoryItem) -> str:
    """`L-0042 · 42055 Schaufelradbagger · B03/2`, z. B. fuer Telegram."""
    name = f"{item.set_number} {item.set_name}" if item.set_number else item.set_name
    if (item.quantity or 1) > 1:
        name = f"{item.quantity}× {name}"
    place = location_label(item) or item.storage_location or "Lagerort fehlt"
    return " · ".join((item.sku or "ohne SKU", name, place))


def open_picks_query():
    return (
        select(InventoryItem)
        .where(
            InventoryItem.status == InventoryStatus.SOLD.value,
            InventoryItem.pick_requested_at.is_not(None),
            InventoryItem.shipped_at.is_(None),
        )
        .order_by(InventoryItem.pick_requested_at, InventoryItem.id)
    )
