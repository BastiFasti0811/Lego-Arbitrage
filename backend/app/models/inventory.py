"""Inventory model - tracks purchased LEGO sets for portfolio management."""

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, Float, Index, Integer, String, Text, event, update
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.orm.attributes import set_committed_value

from app.domain.stock_location import BOX_MAX_LENGTH, SLOT_MAX_LENGTH, sku_for
from app.models.base import Base


class InventoryStatus(StrEnum):
    DRAFT = "DRAFT"
    HOLDING = "HOLDING"
    SOLD = "SOLD"


class InventoryItemType(StrEnum):
    LEGO = "LEGO"
    GENERIC = "GENERIC"


LEGO_PRODUCT_GROUP = "Lego"

# Startliste fuer das Warengruppen-Dropdown; per Freitext erweiterbar,
# gespeicherte Werte kommen per DISTINCT dazu (siehe /product-groups).
PRODUCT_GROUP_SUGGESTIONS = [LEGO_PRODUCT_GROUP, "Elektronik", "Kleidung", "Haushalt", "Spielzeug", "Diverses"]


class InventoryItem(Base):
    __tablename__ = "inventory_items"
    __table_args__ = (
        Index("ix_inventory_status", "status"),
        Index("ix_inventory_set_number", "set_number"),
        Index("uq_inventory_sku", "sku", unique=True),
    )

    # Interne SKU "L-0042", beim Anlegen vergeben (_assign_sku) und danach fest.
    # NULL nur bei Zeilen, die Code von vor der Migration angelegt hat.
    sku: Mapped[str | None] = mapped_column(String(20))

    # Purchase info
    # GENERIC-Artikel haben keine Set-Nummer; LEGO-Anlage erzwingt sie im Schema.
    set_number: Mapped[str | None] = mapped_column(String(20))
    item_type: Mapped[str] = mapped_column(String(20), nullable=False, server_default=InventoryItemType.LEGO.value)
    product_group: Mapped[str] = mapped_column(String(100), nullable=False, server_default=LEGO_PRODUCT_GROUP)
    # eBay-Suchbegriff der Preisrecherche; bei LEGO automatisch "LEGO {set_number}".
    search_query: Mapped[str | None] = mapped_column(String(300))
    # KI-Preisrahmen der letzten Foto-Analyse (PR 2)
    ai_price_min: Mapped[float | None] = mapped_column(Float)
    ai_price_max: Mapped[float | None] = mapped_column(Float)
    ai_analysis_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    set_name: Mapped[str] = mapped_column(String(300), nullable=False)
    theme: Mapped[str | None] = mapped_column(String(100))
    image_url: Mapped[str | None] = mapped_column(Text)
    # buy_price und buy_shipping gelten pro Stueck, nicht fuer die ganze Menge.
    # Dachbodenfunde haben keinen Kaufpreis; Rechnungen ueberspringen sie dann.
    buy_price: Mapped[float | None] = mapped_column(Float)
    buy_shipping: Mapped[float] = mapped_column(Float, default=0.0)
    buy_date: Mapped[date] = mapped_column(Date, nullable=False)
    buy_platform: Mapped[str | None] = mapped_column(String(100))
    buy_url: Mapped[str | None] = mapped_column(Text)
    # Nachschlage-Link, den der Nutzer selbst setzt. BrickMerge und Idealo
    # werden aus der Setnummer erzeugt und brauchen keinen Speicher.
    reference_url: Mapped[str | None] = mapped_column(Text)
    condition: Mapped[str] = mapped_column(String(20), default="NEW_SEALED")
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    notes: Mapped[str | None] = mapped_column(Text)
    # Lagerort: Kiste (z. B. "B03") und optional Beutel/Fach. Ohne Kiste kein Listing.
    location_box: Mapped[str | None] = mapped_column(String(BOX_MAX_LENGTH))
    location_slot: Mapped[str | None] = mapped_column(String(SLOT_MAX_LENGTH))
    # Frueherer Freitext-Lagerort, nur noch Hinweis, solange keine Kiste eingetragen ist.
    storage_location: Mapped[str | None] = mapped_column(String(200))
    # Fertiges Paket je Stueck, von Hand gemessen; alle vier gesetzt oder keines.
    # Leer heisst: Masse aus dem Katalog (app.services.shipping).
    package_length_cm: Mapped[float | None] = mapped_column(Float)
    package_width_cm: Mapped[float | None] = mapped_column(Float)
    package_height_cm: Mapped[float | None] = mapped_column(Float)
    package_weight_kg: Mapped[float | None] = mapped_column(Float)

    # Current valuation (auto-updated by Celery)
    current_market_price: Mapped[float | None] = mapped_column(Float)
    market_price_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Worauf current_market_price beruht: "CONSENSUS" (mindestens zwei Quellen,
    # gruen) oder "BRICKMERGE_ONLY" (nur BrickMerge, gelb). NULL bei Werten aus
    # Zeiten davor oder aus dem Deal-Checker-Snapshot.
    market_price_basis: Mapped[str | None] = mapped_column(String(20))
    # Erzielte eBay-Verkaufspreise: Median, Zahl der Verkaeufe, Abrufzeit. Nur sie
    # tragen einen Startpreis (#48); Angebots- und Haendlerpreise stehen hier nie.
    sold_median_price: Mapped[float | None] = mapped_column(Float)
    sold_sample_size: Mapped[int | None] = mapped_column(Integer)
    sold_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unrealized_profit: Mapped[float | None] = mapped_column(Float)
    unrealized_roi_percent: Mapped[float | None] = mapped_column(Float)

    # Sell signal
    sell_signal_active: Mapped[bool] = mapped_column(Boolean, default=False)
    sell_signal_reason: Mapped[str | None] = mapped_column(Text)

    # Status & sale info
    status: Mapped[str] = mapped_column(String(20), default=InventoryStatus.HOLDING.value)
    # Gesamterloes fuer alle Stuecke des Postens, anders als buy_price kein Stueckpreis.
    sell_price: Mapped[float | None] = mapped_column(Float)
    sell_date: Mapped[date | None] = mapped_column(Date)
    sell_platform: Mapped[str | None] = mapped_column(String(100))
    realized_profit: Mapped[float | None] = mapped_column(Float)
    realized_roi_percent: Mapped[float | None] = mapped_column(Float)
    # Pickzeile: offen vom Verkauf bis zum Versand (app.services.picking).
    pick_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    photos: Mapped[list["InventoryPhoto"]] = relationship(
        back_populates="item",
        lazy="selectin",
        cascade="all, delete-orphan",
        order_by="InventoryPhoto.sort_order",
    )
    listings: Mapped[list["Listing"]] = relationship(
        back_populates="item",
        lazy="selectin",
        cascade="all, delete-orphan",
        order_by="Listing.created_at",
    )

    def __repr__(self) -> str:
        return f"<InventoryItem {self.set_number} '{self.set_name}' {self.status}>"


@event.listens_for(InventoryItem, "after_insert")
def _assign_sku(_mapper, connection, item: InventoryItem) -> None:
    """Jeder Weg ins Inventar (App, Import, Teilen) bekommt so seine SKU."""
    if item.sku is None:
        sku = sku_for(item.id)
        connection.execute(update(InventoryItem.__table__).where(InventoryItem.id == item.id).values(sku=sku))
        set_committed_value(item, "sku", sku)


from app.models.inventory_photo import InventoryPhoto  # noqa: E402
from app.models.listing import Listing  # noqa: E402
