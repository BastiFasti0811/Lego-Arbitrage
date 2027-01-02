"""#46: Zugangsdaten stehen nur in backend/.env, nie in app_settings, API-Antwort oder Log."""

import importlib.util
import logging
import re
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app import logging_setup, runtime_settings
from app.api.routes import settings as settings_routes
from app.config import SECRET_FIELDS, Settings, settings
from app.models import AppSetting
from app.runtime_settings import ENV_ONLY_SETTINGS

SECRET = "synthetic-value-4f8a1c"
MIGRATION = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "c8e4f1a6d3b9_secrets_raus_aus_app_settings.py"
)


class _AsyncSession:
    """Async-Huelle um eine synchrone SQLite-Session, wie in test_remote_scan.py."""

    def __init__(self, session):
        self._session = session
        self.add, self.add_all = session.add, session.add_all

    async def execute(self, statement):
        return self._session.execute(statement)

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()


@pytest.fixture
def db():
    engine = sa.create_engine("sqlite://")
    AppSetting.__table__.create(engine)
    with Session(engine) as session:
        yield _AsyncSession(session)


@pytest.fixture(autouse=True)
def _no_secrets_in_env(monkeypatch):
    for field in SECRET_FIELDS:
        monkeypatch.setattr(settings, field, None)


# --- Quelle ist nur die Umgebung ----------------------------------------------


async def test_a_database_value_never_overrides_or_replaces_the_environment(db, monkeypatch):
    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(runtime_settings, "async_session", _Session)
    db.add_all([
        AppSetting(key="telegram_bot_token", value="alt-aus-db", is_secret=True, category="telegram"),
        AppSetting(key="catawiki_cookie_header", value="alt-aus-db", is_secret=True, category="catawiki"),
        AppSetting(key="telegram_chat_id", value="4711", category="telegram"),
    ])
    await db.commit()
    monkeypatch.setattr(settings, "telegram_bot_token", f" {SECRET}\n")

    values = await runtime_settings.get_settings_map(
        ["telegram_bot_token", "catawiki_cookie_header", "telegram_chat_id"]
    )

    assert values == {"telegram_bot_token": SECRET, "catawiki_cookie_header": None, "telegram_chat_id": "4711"}


# --- API: gesetzt ja/nein ------------------------------------------------------


async def test_settings_api_reports_only_whether_a_secret_is_set(db, monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", SECRET)
    db.add(AppSetting(key="remote_scan_token", value="alt-aus-db", is_secret=True, category="catawiki"))
    db.add(AppSetting(key="whatnot_cookie_header", value="alt-aus-db", is_secret=True, category="whatnot"))
    await db.commit()

    listed = await settings_routes.list_settings(session=db)

    secrets = {item.key: item for item in listed if item.is_secret}
    assert set(secrets) == set(ENV_ONLY_SETTINGS)
    assert {key for key, item in secrets.items() if item.is_set} == {"telegram_bot_token"}
    assert all(item.value is None and item.value_length == 0 for item in secrets.values())
    assert SECRET not in repr(listed) and SECRET[-4:] not in repr(listed) and "alt-aus-db" not in repr(listed)


async def test_listing_seeds_no_secret_rows(db):
    await settings_routes.list_settings(session=db)
    keys = set((await db.execute(sa.select(AppSetting.key))).scalars())
    assert "telegram_chat_id" in keys and not keys & set(ENV_ONLY_SETTINGS)


@pytest.mark.parametrize("key", ENV_ONLY_SETTINGS)
async def test_settings_api_refuses_to_store_a_secret(db, key):
    updates = [
        settings_routes.SettingUpdate(key="telegram_chat_id", value="1"),
        settings_routes.SettingUpdate(key=key, value=SECRET),
    ]
    with pytest.raises(HTTPException) as exc:
        await settings_routes.update_settings(updates, session=db)
    assert exc.value.status_code == 400 and SECRET not in exc.value.detail
    await db.rollback()
    assert (await db.execute(sa.select(AppSetting))).first() is None


# --- Migration gegen echte Zeilen ----------------------------------------------


@pytest.fixture
def migration():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    spec = importlib.util.spec_from_file_location("migration_c8e4f1a6d3b9", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        AppSetting.__table__.create(conn)
        rows = {"telegram_bot_token": SECRET, "catawiki_cookie_header": "", "bricklink_cookie_header": None,
                "whatnot_cookie_header": "", "telegram_chat_id": "4711"}
        for key, value in rows.items():
            conn.execute(sa.insert(AppSetting).values(key=key, value=value, is_secret=False, category="x"))
        module.op = Operations(MigrationContext.configure(conn))
        yield module, lambda: set(conn.execute(sa.select(AppSetting.key)).scalars()), conn


def test_migration_aborts_while_a_stored_secret_is_missing_in_env(migration):
    module, keys, conn = migration
    conn.execute(sa.update(AppSetting).where(AppSetting.key == "catawiki_cookie_header").values(value=SECRET))
    before = keys()
    with pytest.raises(RuntimeError, match="CATAWIKI_COOKIE_HEADER") as exc:
        module.upgrade()
    assert SECRET not in str(exc.value) and "TELEGRAM" not in str(exc.value)
    assert keys() == before


def test_migration_runs_without_a_telegram_token(migration, monkeypatch):
    # Telegram ist optional: warnen, nicht abbrechen.
    module, keys, _ = migration
    warnings = []
    monkeypatch.setattr(module.logger, "warning", lambda text, *args: warnings.append(text % args))
    module.upgrade()
    assert keys() == {"telegram_chat_id"}
    assert len(warnings) == 1 and "TELEGRAM_BOT_TOKEN" in warnings[0] and SECRET not in warnings[0]


def test_migration_deletes_only_the_secret_rows(migration, monkeypatch):
    module, keys, _ = migration
    monkeypatch.setattr(settings, "telegram_bot_token", "rotierter-anderer-wert")
    module.upgrade()
    assert keys() == {"telegram_chat_id"}


# --- Log-Schwaerzung -----------------------------------------------------------


def test_every_credential_field_is_listed():
    looks_secret = re.compile(r"(password|secret|token|api_key|cookie_header)$")
    assert {name for name in Settings.model_fields if looks_secret.search(name)} == set(SECRET_FIELDS)
    assert set(ENV_ONLY_SETTINGS) <= set(SECRET_FIELDS)


@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_configured_values_are_redacted_anywhere(monkeypatch, field):
    monkeypatch.setattr(settings, field, SECRET)
    monkeypatch.setattr(logging_setup, "_secret_values", logging_setup._collect_secret_values())
    assert logging_setup.redact_text(f"Server sagt: {SECRET} abgelehnt") == "Server sagt: <redacted> abgelehnt"


def test_single_cookies_of_a_header_are_redacted(monkeypatch):
    monkeypatch.setattr(settings, "catawiki_cookie_header", f"lang=de; cw_session={SECRET}")
    monkeypatch.setattr(logging_setup, "_secret_values", logging_setup._collect_secret_values())
    text = logging_setup.redact_text(f"lang de, Sitzung {SECRET} abgelaufen")
    assert text == "lang de, Sitzung <redacted> abgelaufen"


@pytest.mark.parametrize("text", [
    f"TELEGRAM_BOT_TOKEN={SECRET}",
    f"password='{SECRET} mit Leerzeichen' x",
    f'{{"client_secret": "{SECRET}", "a": 1}}',
    f"{{'remote_scan_token': '{SECRET}'}}",
    f"anthropic_api_key: {SECRET}",
    f"GET /x?token={SECRET}&a=1",
    f"Cookie: lang=de; s={SECRET}",
    f"{{'Set-Cookie': 'lang=de; s={SECRET}'}}",
    f"Authorization: Bearer {SECRET}",
    f"{{'x-api-key': '{SECRET}'}}",
    f"{{'authorization': 'Basic {SECRET}'}}",
    f"postgresql+asyncpg://lego:{SECRET}@postgres:5432/db",
])
def test_values_behind_a_secret_name_are_redacted(text):
    redacted = logging_setup.redact_text(text)
    assert SECRET not in redacted and "<redacted>" in redacted
    assert logging_setup.redact_text(redacted) == redacted


@pytest.mark.parametrize("text", [
    "Heimrechner-Token: mindestens 24 Zeichen",
    "input_tokens=1200 max_tokens=4000",
    "is_secret=True token=None",
    "token_configured=False",
    "http://localhost:8000/lego/health um 08:40",
])
def test_ordinary_text_stays_readable(text):
    assert logging_setup.redact_text(text) == text


def test_structlog_values_under_a_secret_key_are_redacted():
    event = logging_setup.redact_secrets(None, None, {
        "event": "x", "bot_token": "kurz", "cookie": ["a"], "token": None, "has_token": True, "key": "EING-1",
    })
    assert event == {
        "event": "x", "bot_token": "<redacted>", "cookie": "<redacted>", "token": None, "has_token": True,
        "key": "EING-1",
    }


def test_access_log_args_and_stdlib_tracebacks_are_redacted():
    from uvicorn.logging import AccessFormatter

    logging_setup.quiet_http_client_loggers()
    factory = logging.getLogRecordFactory()
    record = factory("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                     ("127.0.0.1:1", "GET", f"/x?token={SECRET}", "1.1", 200), None)
    line = AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s", use_colors=False).format(record)
    assert SECRET not in line and "/x?token=<redacted>" in line and "200" in line

    # Leerer Wert: die Zeile muss trotzdem erscheinen (Review PR #62, S1).
    record = factory("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                     ("127.0.0.1:1", "GET", "/x?token=", "1.1", 200), None)
    line = AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s", use_colors=False).format(record)
    assert "GET /x?token= HTTP/1.1" in line

    try:
        raise RuntimeError(f"password={SECRET}")
    except RuntimeError as exc:
        info = (type(exc), exc, exc.__traceback__)
    record = factory("celery", logging.ERROR, __file__, 1, "Task failed", (), info)
    line = logging.Formatter("%(message)s").format(record)
    assert SECRET not in line and "RuntimeError: password=<redacted>" in line


def test_an_unknown_key_in_the_env_file_is_named_without_its_value(tmp_path):
    env = tmp_path / ".env"
    env.write_text("EBAY_REFRESH_TOKN=erfundener-wert\n")
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=env)
    assert "ebay_refresh_tokn" in str(exc.value)
    assert "erfundener-wert" not in str(exc.value)
