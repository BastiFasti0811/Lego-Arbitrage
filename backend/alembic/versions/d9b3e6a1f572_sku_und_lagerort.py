"""Interne SKU (L-0042), Lagerort als Kiste/Fach, Pickzeile und Versand.

Bestandsposten bekommen ihre SKU aus der ID. Der Freitext `storage_location`
wird uebernommen, wenn er ganz in Kiste und Fach aufgeht; der Rest steht als
Pruefliste im Migrationslog und in der App unter Lagerort "Ohne Kiste".

Nur nullable Spalten, `storage_location` bleibt stehen: der vorige Code laeuft
mit dem neuen Schema weiter (Rollback). Schon verkaufte Posten bekommen keine
Pickzeile. Die Regeln sind hier eingefroren (Stand app/domain/stock_location.py).

Revision ID: d9b3e6a1f572
Revises: c8e4f1a6d3b9
"""

import logging
import re

import sqlalchemy as sa

from alembic import op

revision = "d9b3e6a1f572"
down_revision = "c8e4f1a6d3b9"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")
items = sa.table(
    "inventory_items",
    sa.column("id", sa.Integer),
    sa.column("sku", sa.String),
    sa.column("set_name", sa.String),
    sa.column("storage_location", sa.String),
    sa.column("location_box", sa.String),
    sa.column("location_slot", sa.String),
)
_FREE_TEXT = re.compile(
    r"(?:kiste|box|b)[\s.\-]*(?P<box>\d{1,3})(?:[\s,;/\-]+(?:(?:beutel|fach)\s*)?(?P<slot>[a-z]?\d{1,3}|[a-z]))?",
    re.IGNORECASE,
)


def _split(text):
    match = _FREE_TEXT.fullmatch(" ".join(text.split()))
    if match is None:
        return None
    return f"B{int(match['box']):02d}", (match["slot"] or "").upper() or None


def upgrade():
    with op.batch_alter_table("inventory_items") as batch:
        batch.add_column(sa.Column("sku", sa.String(length=20), nullable=True))
        batch.add_column(sa.Column("location_box", sa.String(length=20), nullable=True))
        batch.add_column(sa.Column("location_slot", sa.String(length=50), nullable=True))
        batch.add_column(sa.Column("pick_requested_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("shipped_at", sa.DateTime(timezone=True), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.select(items.c.id, items.c.set_name, items.c.storage_location).order_by(items.c.id)).all()
    moved, review = 0, []
    for row in rows:
        values = {"sku": f"L-{row.id:04d}"}
        text = (row.storage_location or "").strip()
        parts = _split(text) if text else None
        if parts:
            values["location_box"], values["location_slot"] = parts
            moved += 1
        elif text:
            review.append(f"{values['sku']} {row.set_name}: {text!r}")
        conn.execute(items.update().where(items.c.id == row.id).values(**values))
    op.create_index("uq_inventory_sku", "inventory_items", ["sku"], unique=True)

    logger.info("SKU vergeben: %d. Lagerort uebernommen: %d. Pruefliste: %d.", len(rows), moved, len(review))
    for line in review:
        logger.warning("Lagerort von Hand eintragen: %s", line)


def downgrade():
    op.drop_index("uq_inventory_sku", table_name="inventory_items")
    with op.batch_alter_table("inventory_items") as batch:
        for name in ("shipped_at", "pick_requested_at", "location_slot", "location_box", "sku"):
            batch.drop_column(name)
