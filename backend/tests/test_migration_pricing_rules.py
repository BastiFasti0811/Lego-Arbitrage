"""Datenmigration auf die neuen Preisregeln (#48), gegen echte Zeilen.

CI migriert nur eine leere DB; hier zaehlen die Bestands-Listings."""

import importlib.util
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"

SETUP = """
CREATE TABLE inventory_items (id INTEGER PRIMARY KEY);
CREATE TABLE listings (
    id INTEGER PRIMARY KEY, status VARCHAR(20), listed_at DATE, check_interval_days INTEGER,
    price_drop_percent FLOAT, next_check_at DATETIME, snoozed_until DATETIME, min_price FLOAT,
    suggested_price FLOAT, suggestion_reason TEXT, suggestion_at DATETIME);
CREATE TABLE listing_price_changes (
    id INTEGER PRIMARY KEY, listing_id INTEGER, changed_at DATETIME, old_price FLOAT, new_price FLOAT);
INSERT INTO listings VALUES
    (1, 'ACTIVE', '2026-12-01', 14, 10, '2026-12-15 00:00:00', NULL, 70, 90, 'alt', '2026-12-15 08:05:00'),
    (2, 'PAUSED', '2026-10-01', 14, 10, '2027-01-03 10:00:00', NULL, 70, NULL, NULL, NULL),
    (3, 'ACTIVE', '2026-12-01', 30, 12, '2026-12-31 00:00:00', NULL, 70, NULL, NULL, NULL),
    (4, 'DRAFT', NULL, 14, 10, NULL, NULL, NULL, NULL, NULL, NULL),
    (5, 'ENDED', '2026-10-01', 14, 10, '2026-10-15 00:00:00', NULL, 70, 90, 'alt', '2026-10-15 08:05:00');
INSERT INTO listing_price_changes VALUES
    (1, 2, '2026-11-01 10:00:00', 120, 110), (2, 2, '2026-12-20 10:00:00', 110, 100);
"""


@pytest.fixture
def migration():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        for statement in filter(str.strip, SETUP.split(";")):
            conn.exec_driver_sql(statement)
        spec = importlib.util.spec_from_file_location("pricing_migration", VERSIONS / "e7a1c4f9b260_preisregeln.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.op = Operations(MigrationContext.configure(conn))
        module.upgrade()
        yield conn, module


def _rows(conn, columns):
    return {row[0]: tuple(row[1:]) for row in conn.exec_driver_sql(f"SELECT id, {columns} FROM listings")}


def test_open_listings_get_the_new_defaults_and_own_values_stay(migration):
    conn, _module = migration
    assert _rows(conn, "check_interval_days, price_drop_percent, min_price") == {
        1: (21, 5, 70), 2: (21, 5, 70), 3: (30, 12, 70), 4: (21, 5, None), 5: (14, 10, 70),
    }


def test_next_check_follows_21_days_and_one_week(migration):
    conn, _module = migration
    days = {key: value and datetime.fromisoformat(value).date().isoformat()
            for key, (value,) in _rows(conn, "next_check_at").items()}
    assert days == {1: "2026-12-22", 2: "2026-12-27", 3: "2026-12-31", 4: None, 5: "2026-10-15"}


def test_old_suggestions_are_dropped_but_history_stays(migration):
    conn, _module = migration
    suggestions = _rows(conn, "suggested_price, suggestion_reason")
    assert suggestions[1] == (None, None)
    assert suggestions[5] == (90, "alt")
    assert conn.exec_driver_sql("SELECT count(*), count(reason) FROM listing_price_changes").one() == (2, 0)


def test_downgrade_restores_the_old_defaults(migration):
    conn, module = migration
    module.downgrade()
    rows = _rows(conn, "check_interval_days, price_drop_percent")
    assert rows[1] == (14, 10) and rows[3] == (30, 12)
    columns = {column["name"] for column in sa.inspect(conn).get_columns("listings")}
    assert "price_note" not in columns
