"""Audit-Protokoll (events) und Aufgabenliste (tasks), #50.

Reine Schema-Migration: zwei neue Tabellen, kein Backfill. Die Aufgaben legt der erste
Abgleich an. Der laufende Code vor diesem Deploy kennt beide Tabellen nicht.

Revision ID: f5a2d8c3b617
Revises: e7a1c4f9b260
"""

import sqlalchemy as sa

from alembic import op

revision = "f5a2d8c3b617"
down_revision = "e7a1c4f9b260"
branch_labels = None
depends_on = None


def _base_columns():
    return (
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def upgrade():
    op.create_table(
        "events",
        *_base_columns(),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(20), nullable=False),
        sa.Column("entity_type", sa.String(30), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_events_entity", "events", ["entity_type", "entity_id"])
    op.create_index("ix_events_item_id", "events", ["item_id"])
    op.create_index("ix_events_occurred_at", "events", ["occurred_at"])

    op.create_table(
        "tasks",
        *_base_columns(),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("entity_type", sa.String(30), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by", sa.String(20), nullable=True),
        sa.Column("resolution", sa.String(30), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_tasks_open",
        "tasks",
        ["kind", "entity_type", "entity_id"],
        unique=True,
        postgresql_where=sa.text("status = 'OPEN'"),
        sqlite_where=sa.text("status = 'OPEN'"),
    )
    op.create_index("ix_tasks_status", "tasks", ["status"])


def downgrade():
    op.drop_table("tasks")
    op.drop_table("events")
