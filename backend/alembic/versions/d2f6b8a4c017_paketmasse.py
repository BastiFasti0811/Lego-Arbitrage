"""Inventar: Paketmasse und Gewicht je Posten fuer den Versandvergleich (#52).

Additiv und NULL-bar: der vorige Code kennt die Spalten nicht und laeuft weiter.

Revision ID: d2f6b8a4c017
Revises: a4d7c1e9f328
"""

import sqlalchemy as sa

from alembic import op

revision = "d2f6b8a4c017"
down_revision = "a4d7c1e9f328"
branch_labels = None
depends_on = None

_COLUMNS = ("package_length_cm", "package_width_cm", "package_height_cm", "package_weight_kg")


def upgrade():
    for name in _COLUMNS:
        op.add_column("inventory_items", sa.Column(name, sa.Float(), nullable=True))


def downgrade():
    for name in reversed(_COLUMNS):
        op.drop_column("inventory_items", name)
