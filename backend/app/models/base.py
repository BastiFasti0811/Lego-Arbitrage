"""SQLAlchemy base and database session management."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import settings

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    pool_pre_ping=True,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
)

async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    """Base model with common columns."""

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Actor(StrEnum):
    """Wer eine Aenderung ausgeloest hat (Audit-Protokoll, `app.models.audit_event`)."""

    SYSTEM = "system"
    HUMAN = "human"


SESSION_ACTOR = "actor"  # Schluessel in session.info; ohne Eintrag gilt SYSTEM


async def get_session() -> AsyncSession:
    """Dependency for FastAPI route injection.

    Ein Aufruf der API ist ein Klick in der App. Celery-Tasks und Werkzeuge oeffnen
    ihre Session selbst und gelten damit als System."""
    async with async_session() as session:
        session.info[SESSION_ACTOR] = Actor.HUMAN
        yield session
