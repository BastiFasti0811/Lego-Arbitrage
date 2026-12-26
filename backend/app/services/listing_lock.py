"""Posten und Listing vor einer Preisaenderung sperren und frisch laden (#48).

Tages-Check und Klicks in der App koennen dasselbe Listing gleichzeitig aendern, und
dazwischen liegt ein eBay-Aufruf. Wer einen Zustand prueft und danach schreibt, haelt
deshalb die Sperre bis zum Commit.

Immer erst der Posten, dann das Listing: In dieser Reihenfolge schreibt auch
SQLAlchemy beide beim Verkauf, sonst droht ein Deadlock. SQLite ignoriert die Sperre.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import InventoryItem
from app.models.listing import Listing


async def lock_listing(
    session: AsyncSession, item_id: int, listing_id: int
) -> tuple[InventoryItem | None, Listing | None]:
    """Aktueller Stand beider Zeilen, gesperrt bis Commit oder Rollback. None, wenn es sie nicht mehr gibt."""
    item = await session.execute(
        select(InventoryItem)
        .where(InventoryItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    listing = await session.execute(
        select(Listing)
        .where(Listing.id == listing_id, Listing.item_id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return item.scalar_one_or_none(), listing.scalar_one_or_none()
