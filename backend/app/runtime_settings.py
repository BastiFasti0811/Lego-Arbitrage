"""Helpers for runtime settings stored in the database.

Secrets are the exception: they come from the environment (backend/.env) only
and are never read from or written to app_settings (#46).
"""

from collections.abc import Iterable

from sqlalchemy import select

from app.config import settings as env_settings
from app.models.base import async_session
from app.models.settings import AppSetting

# Runtime settings that hold credentials. Each key is also the name of the
# Settings field and, in upper case, of the variable in backend/.env.
ENV_ONLY_SETTINGS = (
    "telegram_bot_token",
    "catawiki_cookie_header",
    "bricklink_cookie_header",
    "remote_scan_token",
)


def env_secret(key: str) -> str | None:
    """Return a credential from the environment, None when unset or blank."""
    if key not in ENV_ONLY_SETTINGS:
        raise KeyError(key)
    return (getattr(env_settings, key) or "").strip() or None


async def get_settings_map(keys: Iterable[str]) -> dict[str, str | None]:
    """Return DB-backed settings with env fallbacks; credentials come from env only."""
    requested_keys = list(dict.fromkeys(keys))
    if not requested_keys:
        return {}

    values: dict[str, str | None] = {key: env_secret(key) for key in requested_keys if key in ENV_ONLY_SETTINGS}
    db_keys = [key for key in requested_keys if key not in values]

    if db_keys:
        async with async_session() as session:
            result = await session.execute(select(AppSetting).where(AppSetting.key.in_(db_keys)))
            for setting in result.scalars():
                values[setting.key] = setting.value

    fallback_map = {
        "telegram_chat_id": env_settings.telegram_chat_id,
        "telegram_alert_on_go_only": str(env_settings.telegram_alert_on_go_only).lower(),
        "app_public_url": env_settings.app_public_url,
    }

    for key in requested_keys:
        values.setdefault(key, fallback_map.get(key))

    return values


def as_bool(value: str | bool | None, default: bool = False) -> bool:
    """Parse a truthy runtime setting."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
