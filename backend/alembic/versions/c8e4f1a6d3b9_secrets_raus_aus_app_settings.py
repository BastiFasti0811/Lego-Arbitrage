"""Zugangsdaten aus app_settings loeschen, sie stehen nur noch in backend/.env (#46).

Bricht ab, solange ein in der DB gesetzter Wert in der Umgebung fehlt: sonst
waere er weg und z. B. Telegram stumm. Die Meldung nennt nur Namen, nie Werte.
Verglichen wird nicht auf Gleichheit, denn beim Umzug darf rotiert werden.

deploy-prod.sh startet die Migration mit `compose run`, also mit der aktuellen
backend/.env. Downgrade stellt nichts wieder her: der vorige Code liest
TELEGRAM_BOT_TOKEN ohne DB-Zeile ebenfalls aus der Umgebung. Cookies und
REMOTE_SCAN_TOKEN kennt er nur aus der DB (docs/deploy.md#no-secrets-in-the-database).

Revision ID: c8e4f1a6d3b9
Revises: b7d2e9f4a1c6
"""

import sqlalchemy as sa

from alembic import op
from app.config import settings

revision = "c8e4f1a6d3b9"
down_revision = "b7d2e9f4a1c6"
branch_labels = None
depends_on = None

MOVED_KEYS = ("telegram_bot_token", "catawiki_cookie_header", "bricklink_cookie_header", "remote_scan_token")
# Die Whatnot-Anbindung gibt es nicht mehr, der Wert hat keinen Leser.
ORPHANED_KEYS = ("whatnot_cookie_header",)

app_settings = sa.table("app_settings", sa.column("key", sa.String), sa.column("value", sa.Text))


def upgrade():
    rows = op.get_bind().execute(
        sa.select(app_settings.c.key, app_settings.c.value).where(app_settings.c.key.in_(MOVED_KEYS))
    )
    stored = {row.key for row in rows if (row.value or "").strip()}
    missing = [key.upper() for key in MOVED_KEYS if key in stored and not (getattr(settings, key, None) or "").strip()]
    if missing:
        raise RuntimeError(
            f"In backend/.env fehlen: {', '.join(missing)}. Erst dort eintragen (docs/deploy.md#secrets), "
            "dann erneut migrieren. Es wurde nichts geloescht."
        )
    op.execute(sa.delete(app_settings).where(app_settings.c.key.in_(MOVED_KEYS + ORPHANED_KEYS)))


def downgrade():
    pass
