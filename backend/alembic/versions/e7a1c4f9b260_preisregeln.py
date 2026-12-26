"""Preisregeln nach Delta-Prompt (#48): 21 Tage / 5 %, Grund je Aenderung, Aufrufe, Verkaufsdaten.

Neue Spalten sind NULL-bar, der vorige Code laeuft damit weiter. Offene Listings
mit den alten Vorgaben (14 Tage, 10 %) bekommen die neuen; selbst gewaehlte Werte
bleiben. Offene Vorschlaege stammen aus der alten Preistreppe und fallen weg, der
naechste Termin wird neu gerechnet. Beendete Listings sind Historie und bleiben.

Das Downgrade stellt die alten Vorgaben her, die verworfenen Vorschlaege nicht.

Revision ID: e7a1c4f9b260
Revises: d2f6b8a4c017
"""

from datetime import UTC, date, datetime, time, timedelta

import sqlalchemy as sa

from alembic import op

revision = "e7a1c4f9b260"
down_revision = "d2f6b8a4c017"
branch_labels = None
depends_on = None

_DAYS_BETWEEN_DROPS = 7
_OLD, _NEW = (14, 10.0), (21, 5.0)

_timestamp = sa.DateTime(timezone=True)
_COLUMNS = {
    "listings": (
        ("price_note", sa.Text()),
        ("view_count", sa.Integer()),
        ("watcher_count", sa.Integer()),
        ("engagement_at", _timestamp),
    ),
    "listing_price_changes": (("reason", sa.Text()), ("source", sa.String(20))),
    "inventory_items": (
        ("sold_median_price", sa.Float()),
        ("sold_sample_size", sa.Integer()),
        ("sold_checked_at", _timestamp),
    ),
}

_listings = sa.table(
    "listings",
    sa.column("id", sa.Integer),
    sa.column("status", sa.String),
    sa.column("listed_at", sa.Date),
    sa.column("check_interval_days", sa.Integer),
    sa.column("price_drop_percent", sa.Float),
    sa.column("next_check_at", _timestamp),
    sa.column("snoozed_until", _timestamp),
    sa.column("suggested_price", sa.Float),
    sa.column("suggestion_reason", sa.Text),
    sa.column("suggestion_at", _timestamp),
)
_changes = sa.table(
    "listing_price_changes", sa.column("listing_id", sa.Integer), sa.column("changed_at", _timestamp)
)


def _next_check(listed_at: date, interval: int, changed_at: datetime | None) -> datetime:
    first_drop = datetime.combine(listed_at, time(), tzinfo=UTC) + timedelta(days=interval)
    if changed_at is None:
        return first_drop
    if changed_at.tzinfo is None:  # SQLite
        changed_at = changed_at.replace(tzinfo=UTC)
    return max(first_drop, changed_at + timedelta(days=_DAYS_BETWEEN_DROPS))


def _switch_defaults(old: tuple[int, float], new: tuple[int, float]) -> None:
    open_listings = _listings.c.status.in_(("DRAFT", "ACTIVE", "PAUSED"))
    for column, before, after in zip(("check_interval_days", "price_drop_percent"), old, new, strict=True):
        op.execute(
            sa.update(_listings).where(open_listings, _listings.c[column] == before).values({column: after})
        )
        if op.get_bind().dialect.name == "postgresql":  # SQLite (Tests) kann keine Vorgabe aendern
            op.alter_column("listings", column, server_default=f"{after:g}")


def upgrade():
    for table, columns in _COLUMNS.items():
        for name, column_type in columns:
            op.add_column(table, sa.Column(name, column_type, nullable=True))
    _switch_defaults(_OLD, _NEW)

    bind = op.get_bind()
    last_changes = dict(
        bind.execute(
            sa.select(_changes.c.listing_id, sa.func.max(_changes.c.changed_at)).group_by(_changes.c.listing_id)
        )
        .tuples()
        .all()
    )
    running = bind.execute(
        sa.select(_listings.c.id, _listings.c.listed_at, _listings.c.check_interval_days).where(
            _listings.c.status.in_(("ACTIVE", "PAUSED"))
        )
    ).all()
    for row in running:
        values = {"suggested_price": None, "suggestion_reason": None, "suggestion_at": None, "snoozed_until": None}
        if row.listed_at is not None:
            values["next_check_at"] = _next_check(row.listed_at, row.check_interval_days, last_changes.get(row.id))
        bind.execute(sa.update(_listings).where(_listings.c.id == row.id).values(values))


def downgrade():
    _switch_defaults(_NEW, _OLD)
    for table, columns in _COLUMNS.items():
        for name, _type in reversed(columns):
            op.drop_column(table, name)
