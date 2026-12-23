"""Kleinanzeigen-Browserweg stilllegen: offene Auftraege schliessen, Schalter weg (#45).

ADR 0002, Entscheidung 22.12.2026: kein Bot fuer Kleinanzeigen. Erster von zwei
Schritten (expand/contract, docs/deploy.md): Der neue Code liest
`listing_posting_jobs` nicht mehr, der vorige braucht sie bis zum Containertausch
und nach einem Rollback noch. Das DROP folgt deshalb erst in der naechsten
Auslieferung; bis dahin kennt `alembic/env.py` sie als stillgelegt.

Wartende Auftraege werden CANCELLED, damit auch ein zurueckgerollter Code nichts
mehr einstellt. Laeuft gerade einer (IN_PROGRESS), bricht die Migration ab.

Revision ID: e1b8d5c3a720
Revises: c8e4f1a6d3b9
"""

import sqlalchemy as sa

from alembic import op

revision = "e1b8d5c3a720"
down_revision = "c8e4f1a6d3b9"
branch_labels = None
depends_on = None

SETTING_KEY = "ka_autopost_without_approval"

app_settings = sa.table("app_settings", sa.column("key", sa.String))
jobs = sa.table(
    "listing_posting_jobs",
    sa.column("id", sa.Integer),
    sa.column("status", sa.String),
    sa.column("finished_at", sa.DateTime(timezone=True)),
    sa.column("error", sa.Text),
)


def upgrade():
    running = op.get_bind().execute(sa.select(jobs.c.id).where(jobs.c.status == "IN_PROGRESS")).scalars().all()
    if running:
        raise RuntimeError(
            f"Einstell-Auftrag {', '.join(map(str, running))} laeuft noch (IN_PROGRESS). Erst abschliessen, dann "
            "erneut migrieren. Es wurde nichts geaendert."
        )
    op.execute(
        sa.update(jobs)
        .where(jobs.c.status.in_(("REQUESTED", "APPROVED")))
        .values(status="CANCELLED", finished_at=sa.func.now(), error="Browserweg abgeschaltet (ADR 0002, 22.12.2026)")
    )
    op.execute(sa.delete(app_settings).where(app_settings.c.key == SETTING_KEY))


def downgrade():
    # Abgebrochene Auftraege bleiben abgebrochen; den Schalter legt der vorige
    # Code beim Oeffnen der Einstellungen selbst wieder an (false).
    pass
