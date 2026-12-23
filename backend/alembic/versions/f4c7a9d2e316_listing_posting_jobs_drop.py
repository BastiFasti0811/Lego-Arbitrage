"""Stillgelegte Tabelle listing_posting_jobs loeschen (#45, zweiter Schritt).

Erst ausliefern, wenn das Release mit e1b8d5c3a720 in Prod laeuft: Der Code davor
liest die Tabelle noch (expand/contract, docs/deploy.md). Jede Zeile geht vor dem
Loeschen ins Log. Der Downgrade legt die Tabelle leer wieder an.

Revision ID: f4c7a9d2e316
Revises: e1b8d5c3a720
"""

import json
import logging

import sqlalchemy as sa

from alembic import op

revision = "f4c7a9d2e316"
down_revision = "e1b8d5c3a720"
branch_labels = None
depends_on = None

TABLE = "listing_posting_jobs"

_OPEN_JOB_SQL = sa.text("status IN ('REQUESTED','APPROVED','IN_PROGRESS')")
_RUNNING_JOB_SQL = sa.text("status = 'IN_PROGRESS'")

logger = logging.getLogger("alembic.runtime.migration")


def upgrade():
    rows = op.get_bind().execute(sa.text(f"SELECT * FROM {TABLE} ORDER BY id")).mappings().all()
    for row in rows:
        logger.info("%s geloescht: %s", TABLE, json.dumps(dict(row), default=str, ensure_ascii=False))
    op.drop_table(TABLE)


def downgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("listing_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("dry_run", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("approved_by", sa.String(20), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_url", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["listing_id"], ["listings.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_listing_posting_jobs_listing_id", TABLE, ["listing_id"])
    op.create_index("ix_listing_posting_jobs_status", TABLE, ["status"])
    op.create_index(
        "uq_listing_posting_jobs_open",
        TABLE,
        ["listing_id"],
        unique=True,
        sqlite_where=_OPEN_JOB_SQL,
        postgresql_where=_OPEN_JOB_SQL,
    )
    op.create_index(
        "uq_listing_posting_jobs_running",
        TABLE,
        ["status"],
        unique=True,
        sqlite_where=_RUNNING_JOB_SQL,
        postgresql_where=_RUNNING_JOB_SQL,
    )
