"""Fotos eines Postens: eigene Aufnahmen und das offizielle Set-Bild (`kind`)."""

from sqlalchemy import ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.domain.photos import PhotoKind
from app.models.base import Base

_OFFICIAL_SQL = text("kind = 'official'")


class InventoryPhoto(Base):
    __tablename__ = "inventory_photos"
    __table_args__ = (
        # Hoechstens ein offizielles Bild je Posten.
        Index(
            "uq_inventory_photos_official",
            "item_id",
            unique=True,
            postgresql_where=_OFFICIAL_SQL,
            sqlite_where=_OFFICIAL_SQL,
        ),
    )

    item_id: Mapped[int] = mapped_column(ForeignKey("inventory_items.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255))
    content_type: Mapped[str | None] = mapped_column(String(100))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default=PhotoKind.OWN.value, server_default=PhotoKind.OWN.value
    )
    # Herkunft des offiziellen Bilds, bei eigenen Fotos NULL.
    source: Mapped[str | None] = mapped_column(String(100))
    source_url: Mapped[str | None] = mapped_column(Text)

    item: Mapped["InventoryItem"] = relationship(back_populates="photos")


from app.models.inventory import InventoryItem  # noqa: E402
