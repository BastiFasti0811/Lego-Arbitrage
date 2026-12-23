"""Stilllegung des Kleinanzeigen-Browserwegs gegen echte Zeilen (CI migriert nur eine leere DB)."""

import importlib.util
import logging
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _run(conn, filename, step="upgrade"):
    spec = importlib.util.spec_from_file_location(filename, VERSIONS / f"{filename}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = Operations(MigrationContext.configure(conn))
    getattr(module, step)()


@pytest.fixture
def conn():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE listings (id INTEGER PRIMARY KEY)"))
        connection.execute(sa.text("INSERT INTO listings (id) VALUES (38), (44), (45)"))
        connection.execute(sa.text("CREATE TABLE app_settings (key VARCHAR(100), value TEXT)"))
        connection.execute(
            sa.text(
                "INSERT INTO app_settings VALUES ('ka_autopost_without_approval', 'true'), ('bricklink_scan_urls', 'x')"
            )
        )
        _run(connection, "a9f3c5e2d7b1_listing_posting_jobs")
        _job(connection, 38, "DRAFT_SAVED")  # die eine Zeile aus Prod (Testlauf 02.11.2026)
        yield connection
    engine.dispose()


def _job(conn, listing_id, status):
    conn.execute(
        sa.text(
            "INSERT INTO listing_posting_jobs (listing_id, action, status, dry_run, requested_at)"
            " VALUES (:listing_id, 'CREATE', :status, 1, '2026-11-02 12:22:06')"
        ),
        {"listing_id": listing_id, "status": status},
    )


def _rows(conn):
    return conn.execute(sa.text("SELECT listing_id, status, finished_at FROM listing_posting_jobs ORDER BY id")).all()


def _settings(conn):
    return conn.execute(sa.text("SELECT key FROM app_settings ORDER BY key")).scalars().all()


def test_open_jobs_are_closed_and_history_and_other_settings_stay(conn):
    _job(conn, 44, "REQUESTED")
    _job(conn, 45, "APPROVED")

    _run(conn, "e1b8d5c3a720_ka_browserweg_stilllegen")

    rows = _rows(conn)
    assert [(r.listing_id, r.status) for r in rows] == [(38, "DRAFT_SAVED"), (44, "CANCELLED"), (45, "CANCELLED")]
    assert rows[0].finished_at is None
    assert all(r.finished_at for r in rows[1:])
    assert _settings(conn) == ["bricklink_scan_urls"]


def test_running_job_aborts_without_changes(conn):
    _job(conn, 44, "IN_PROGRESS")
    _job(conn, 45, "APPROVED")

    with pytest.raises(RuntimeError, match="IN_PROGRESS"):
        _run(conn, "e1b8d5c3a720_ka_browserweg_stilllegen")

    assert [r.status for r in _rows(conn)] == ["DRAFT_SAVED", "IN_PROGRESS", "APPROVED"]
    assert "ka_autopost_without_approval" in _settings(conn)


def test_drop_logs_rows_and_downgrade_restores_the_empty_table(conn, caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")

    _run(conn, "f4c7a9d2e316_listing_posting_jobs_drop")

    assert "listing_posting_jobs" not in sa.inspect(conn).get_table_names()
    assert '"listing_id": 38' in caplog.text and "DRAFT_SAVED" in caplog.text

    _run(conn, "f4c7a9d2e316_listing_posting_jobs_drop", "downgrade")
    assert _rows(conn) == []
    assert len(sa.inspect(conn).get_indexes("listing_posting_jobs")) == 4
