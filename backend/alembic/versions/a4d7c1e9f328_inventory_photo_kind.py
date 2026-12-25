"""Fotos: Art (own/official) und Quelle fuer das offizielle Set-Bild (#53).

Additiv: der vorige Code kennt die Spalten nicht und legt weiter eigene Fotos
an, `kind` kommt dann aus dem Server-Default.

Revision ID: a4d7c1e9f328
Revises: c8e4f1a6d3b9
"""

import sqlalchemy as sa

from alembic import op

revision = "a4d7c1e9f328"
down_revision = "c8e4f1a6d3b9"
branch_labels = None
depends_on = None

_OFFICIAL = sa.text("kind = 'official'")


def upgrade():
    op.add_column("inventory_photos", sa.Column("kind", sa.String(length=20), nullable=False, server_default="own"))
    op.add_column("inventory_photos", sa.Column("source", sa.String(length=100), nullable=True))
    op.add_column("inventory_photos", sa.Column("source_url", sa.Text(), nullable=True))
    op.create_index(
        "uq_inventory_photos_official",
        "inventory_photos",
        ["item_id"],
        unique=True,
        postgresql_where=_OFFICIAL,
        sqlite_where=_OFFICIAL,
    )


def downgrade():
    op.drop_index("uq_inventory_photos_official", table_name="inventory_photos")
    op.drop_column("inventory_photos", "source_url")
    op.drop_column("inventory_photos", "source")
    op.drop_column("inventory_photos", "kind")
