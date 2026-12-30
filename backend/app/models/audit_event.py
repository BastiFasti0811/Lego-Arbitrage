"""Audit-Protokoll: wer hat wann was an Artikeln und Listings geaendert (#50).

Die Ereignisse schreibt ein Hook an jeder SQLAlchemy-Session, nicht der einzelne
Aufrufer. So sind Routen, Celery-Tasks und Werkzeuge erfasst, auch kuenftige, und
Ereignis und Aenderung landen in derselben Transaktion. Der Hook sitzt im
Modell-Paket, weil jeder Prozess es laedt.

Er sieht nur Aenderungen ueber ORM-Objekte. Ein `update(Listing)` oder rohes SQL
ginge an ihm vorbei; beides gibt es fuer diese Tabellen nicht.
"""

from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import JSON, DateTime, Index, Integer, String, event, insert, inspect
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.models.base import SESSION_ACTOR, Actor, Base
from app.models.inventory import InventoryItem
from app.models.listing import Listing


class AuditEntity(StrEnum):
    INVENTORY_ITEM = "inventory_item"
    LISTING = "listing"


class AuditAction(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    PRICE_CHANGED = "price_changed"
    STATUS_CHANGED = "status_changed"  # geht vor, wenn sich zugleich der Preis aendert
    DELETED = "deleted"


class AuditEvent(Base):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_entity", "entity_type", "entity_id"),
        Index("ix_events_item_id", "item_id"),
        Index("ix_events_occurred_at", "occurred_at"),
    )

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor: Mapped[str] = mapped_column(String(20), nullable=False)  # Actor
    entity_type: Mapped[str] = mapped_column(String(30), nullable=False)  # AuditEntity
    # Bewusst ohne Fremdschluessel: Das Protokoll ueberlebt geloeschte Zeilen.
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[int | None] = mapped_column(Integer)  # zugehoeriger Artikel, auch bei Listings
    action: Mapped[str] = mapped_column(String(30), nullable=False)  # AuditAction
    # Nur die geaenderten Felder; beim Anlegen und Loeschen alle belegten.
    before: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    after: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))

    def __repr__(self) -> str:
        return f"<AuditEvent {self.entity_type}={self.entity_id} {self.action} by {self.actor}>"


# Zeitstempel und abgeleitete Werte: Sie aendern sich bei jedem Bewertungslauf oder
# Tages-Check und sagen nichts, was nicht schon in einem anderen Feld steht.
_IGNORED = {
    "id", "created_at", "updated_at",
    "market_price_updated_at", "sold_checked_at", "unrealized_profit", "unrealized_roi_percent",
    "next_check_at", "floor_notified_at", "engagement_at", "suggestion_at",
}  # fmt: skip
_PRICE_FIELDS = {
    "buy_price", "current_market_price", "sell_price",
    "current_price", "min_price", "suggested_price",
}  # fmt: skip
_ENTITIES = {InventoryItem: AuditEntity.INVENTORY_ITEM, Listing: AuditEntity.LISTING}
_FIELDS = {
    model: [attr.key for attr in inspect(model).column_attrs if attr.key not in _IGNORED] for model in _ENTITIES
}


def _json_value(value):
    return value.isoformat() if isinstance(value, date) else value  # datetime ist auch ein date


def _snapshot(obj) -> dict:
    """Belegte Felder. Aus `__dict__`, weil ein Nachladen im Flush nicht erlaubt ist."""
    return {key: _json_value(obj.__dict__[key]) for key in _FIELDS[type(obj)] if obj.__dict__.get(key) is not None}


def _changes(obj) -> tuple[dict, dict]:
    before, after = {}, {}
    attrs = inspect(obj).attrs
    for key in _FIELDS[type(obj)]:
        history = attrs[key].history
        if not history.added:
            continue
        after[key] = _json_value(history.added[0])
        if history.deleted:  # leer, wenn der alte Wert nie geladen war: dann fehlt er statt falsch zu sein
            before[key] = _json_value(history.deleted[0])
    return before, after


def _update_action(after: dict) -> AuditAction:
    if "status" in after:
        return AuditAction.STATUS_CHANGED
    return AuditAction.PRICE_CHANGED if _PRICE_FIELDS & after.keys() else AuditAction.UPDATED


@event.listens_for(Session, "after_flush")
def _write_audit_events(session: Session, _flush_context) -> None:
    now = datetime.now(UTC)
    actor = session.info.get(SESSION_ACTOR, Actor.SYSTEM).value
    rows = []

    def record(obj, action: AuditAction, before: dict | None, after: dict | None) -> None:
        rows.append(
            {
                "occurred_at": now,
                "actor": actor,
                "entity_type": _ENTITIES[type(obj)].value,
                "entity_id": obj.__dict__["id"],
                "item_id": obj.__dict__.get("item_id") if isinstance(obj, Listing) else obj.__dict__["id"],
                "action": action.value,
                "before": before,
                "after": after,
            }
        )

    for obj in session.new:
        if type(obj) in _ENTITIES:
            record(obj, AuditAction.CREATED, None, _snapshot(obj))
    for obj in session.dirty:
        if type(obj) in _ENTITIES:
            before, after = _changes(obj)
            if after:
                record(obj, _update_action(after), before, after)
    for obj in session.deleted:
        if type(obj) in _ENTITIES:
            record(obj, AuditAction.DELETED, _snapshot(obj), None)
    if rows:
        session.connection().execute(insert(AuditEvent.__table__), rows)
