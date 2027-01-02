"""Posten und Listing vor einer Aenderung sperren und frisch laden (#48, #114).

Tages-Check, Verkaufsabgleich und Klicks in der App koennen dasselbe Listing gleichzeitig aendern, und
dazwischen liegt ein eBay-Aufruf. Wer einen Zustand prueft und danach schreibt, haelt
deshalb die Sperre bis zum Commit.

Immer erst der Posten, dann das Listing: In dieser Reihenfolge schreibt auch
SQLAlchemy beide beim Verkauf, sonst droht ein Deadlock. SQLite ignoriert die Sperre.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import InventoryItem
from app.models.listing import Listing


async def lock_item(session: AsyncSession, item_id: int) -> InventoryItem | None:
    """Aktueller Stand des Postens samt Fotos und Listings, gesperrt bis Commit oder Rollback.

    Haelt auch jeden auf, der ein Listing des Postens aendert: `lock_listing` beginnt hier."""
    item = await session.execute(
        select(InventoryItem)
        .where(InventoryItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return item.scalar_one_or_none()


async def lock_listing(
    session: AsyncSession, item_id: int, listing_id: int
) -> tuple[InventoryItem | None, Listing | None]:
    """Aktueller Stand beider Zeilen, gesperrt bis Commit oder Rollback. None, wenn es sie nicht mehr gibt."""
    item = await lock_item(session, item_id)
    listing = await session.execute(
        select(Listing)
        .where(Listing.id == listing_id, Listing.item_id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return item, listing.scalar_one_or_none()
