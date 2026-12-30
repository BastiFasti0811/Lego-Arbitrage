"""Aufgaben fuer Sebastian, sichtbar auf der Startseite (#50).

Nicht verwechseln mit `app.tasks`: Das sind Celery-Hintergrundlaeufe. Eine Aufgabe
hier erledigt ein Mensch. Wann sie entsteht und endet: `app.services.work_tasks`.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import JSON, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class TaskKind(StrEnum):
    KLEINANZEIGEN_EINSTELLEN = "kleinanzeigen_einstellen"
    KLEINANZEIGEN_ENTFERNEN = "kleinanzeigen_entfernen"
    EBAY_BEENDEN = "ebay_beenden"
    PREIS_BESTAETIGEN = "preis_bestaetigen"
    # Nachricht, Preisvorschlag oder Retoure eines Kaeufers. Nur anzeigen, nie
    # beantworten. Noch legt sie nichts an: Es fehlt eine Datenquelle. Erwartetes
    # payload: {"type": "nachricht|preisvorschlag|retoure", "label", "from", "text", "url"}
    NACHRICHT_ANSEHEN = "nachricht_ansehen"
    PRUEFUNG_90D = "pruefung_90d"


class TaskStatus(StrEnum):
    OPEN = "OPEN"
    DONE = "DONE"


class ReviewResolution(StrEnum):
    """Antworten auf die 90-Tage-Pruefung. Die App haelt sie nur fest und fuehrt nichts aus."""

    WAIT = "weiter_warten"
    BUNDLE = "buendeln"
    OTHER_PLATFORM = "anderes_portal"


_OPEN_SQL = text("status = 'OPEN'")


class WorkTask(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        # Hoechstens eine offene Aufgabe je Art und Gegenstand.
        Index(
            "uq_tasks_open",
            "kind",
            "entity_type",
            "entity_id",
            unique=True,
            sqlite_where=_OPEN_SQL,
            postgresql_where=_OPEN_SQL,
        ),
        Index("ix_tasks_status", "status"),
    )

    kind: Mapped[str] = mapped_column(String(40), nullable=False)  # TaskKind
    entity_type: Mapped[str] = mapped_column(String(30), nullable=False)  # AuditEntity
    # Ohne Fremdschluessel: Erledigte Aufgaben bleiben auch nach dem Loeschen lesbar.
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)  # 1 = zuerst
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[str | None] = mapped_column(String(20))  # Actor
    resolution: Mapped[str | None] = mapped_column(String(30))  # ReviewResolution

    def __repr__(self) -> str:
        return f"<WorkTask {self.kind} {self.entity_type}={self.entity_id} {self.status}>"
