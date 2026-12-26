"""Settings API for DB-backed runtime configuration.

Credentials are not settings: they live in backend/.env. The API only reports
whether each one is set and refuses to store one (#46).
"""

import re
from datetime import date

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AppSetting, get_session
from app.models.heartbeat import TaskHeartbeat
from app.models.listing import Listing, ListingStatus
from app.models.listing_posting_job import OPEN_POSTING_STATUSES, ListingPostingJob
from app.runtime_settings import ENV_ONLY_SETTINGS, env_secret, get_settings_map
from app.services.listing_prepare import switch_drafts
from app.services.pricing_rules import (
    CONFIRMATIONS_REQUIRED,
    DEFAULT_RULES,
    LIMITS,
    SETTING_AUTO_PRICING,
    SETTING_PREFIX,
    load_rules,
    parse_rule,
)
from app.services.sales_mode import FEES, NOTES, SETTING_SALES_MODE, SalesMode, text_problem
from app.tasks.celery_app import celery_app

logger = structlog.get_logger()
router = APIRouter()
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)


# Whitespace plus the invisible characters that come along when a token is
# copied out of a rendered page or a chat client.
_INVISIBLE_RE = re.compile(r"[\s​-‍­﻿]")


def describe_stored_value(value: str | None) -> tuple[int, bool]:
    """Length and invisible characters of a stored value.

    A chat id pasted with a zero-width space looks correct in the UI and still
    fails; these two facts make that visible.
    """
    if not value:
        return 0, False
    return len(value), bool(_INVISIBLE_RE.search(value))


class SettingResponse(BaseModel):
    key: str
    value: str | None
    is_secret: bool
    category: str
    label: str | None
    description: str | None
    value_length: int = 0
    has_whitespace: bool = False
    # Secrets only: whether backend/.env sets the variable. Never the value.
    is_set: bool | None = None

    model_config = {"from_attributes": True}


class SettingUpdate(BaseModel):
    key: str
    value: str | None


# Credentials from backend/.env, shown as "set yes/no". Keys = ENV_ONLY_SETTINGS.
SECRET_SETTINGS = [
    {
        "key": "telegram_bot_token",
        "category": "telegram",
        "label": "Telegram Bot Token",
        "description": "Token von @BotFather",
    },
    {
        "key": "catawiki_cookie_header",
        "category": "catawiki",
        "label": "Cookie Header",
        "description": "Optionaler Cookie-Header fuer geschuetzte Catawiki-Requests",
    },
    {
        "key": "remote_scan_token",
        "category": "catawiki",
        "label": "Heimrechner-Token",
        "description": (
            "Zufallswert (mind. 24 Zeichen), den auch das Scan-Skript auf dem Heimrechner kennt. "
            "Oeffnet nur die Catawiki-Scan-Schnittstelle, nicht die App; der Heimrechner "
            "bekommt damit auch den Catawiki-Cookie-Header."
        ),
    },
    {
        "key": "bricklink_cookie_header",
        "category": "bricklink",
        "label": "Cookie Header",
        "description": "Optionaler Cookie-Header fuer geschuetzte BrickLink-Requests",
    },
]

DEFAULT_SETTINGS = [
    {
        "key": "telegram_chat_id",
        "category": "telegram",
        "label": "Telegram Chat ID",
        "description": "Deine Chat ID fuer Notifications",
    },
    {
        "key": "telegram_alert_on_go_only",
        "category": "telegram",
        "label": "Nur GO Alerts",
        "description": "Nur GO/GO_STAR Benachrichtigungen senden",
        "value": "true",
    },
    {
        "key": "app_public_url",
        "category": "telegram",
        "label": "App-Adresse für Links",
        "description": "Adresse, unter der das Handy die App erreicht, z. B. http://victus.<tailnet>.ts.net/lego. "
        "Ohne sie fehlt im Deal-Alert der Knopf „Im Checker“.",
    },
    {
        "key": "catawiki_user_agent",
        "category": "catawiki",
        "label": "User Agent",
        "description": "Optionaler User Agent fuer Catawiki-Scans",
        "value": DEFAULT_USER_AGENT,
    },
    {
        "key": "catawiki_scan_urls",
        "category": "catawiki",
        "label": "Scan URLs",
        "description": "Eine Kategorie-URL pro Zeile",
    },
    {
        "key": "catawiki_max_results_per_url",
        "category": "catawiki",
        "label": "Max Ergebnisse pro URL",
        "description": "Begrenzt, wie viele Lots pro Kategorie verarbeitet werden",
        "value": "20",
    },
    {
        "key": "catawiki_scan_frequency",
        "category": "catawiki",
        "label": "Automatischer Scan",
        "description": "daily = taeglich 08:40, weekly = Sonntag 08:40, off = aus (Europe/Berlin)",
        "value": "off",
    },
    {
        "key": "bricklink_user_agent",
        "category": "bricklink",
        "label": "User Agent",
        "description": "Optionaler User Agent fuer BrickLink-Scans",
        "value": DEFAULT_USER_AGENT,
    },
    {
        "key": "bricklink_scan_urls",
        "category": "bricklink",
        "label": "Scan URLs",
        "description": "Eine BrickLink-Such- oder Store-URL pro Zeile",
    },
    {
        "key": "bricklink_max_results_per_url",
        "category": "bricklink",
        "label": "Max Ergebnisse pro URL",
        "description": "Begrenzt, wie viele Lots pro BrickLink-URL verarbeitet werden",
        "value": "20",
    },
    {
        "key": "ka_autopost_without_approval",
        "category": "kleinanzeigen",
        "label": "Ohne Freigabe einstellen",
        "description": (
            "true = der Agent stellt freigegebene Kleinanzeigen-Entwürfe ohne Klick je Anzeige ein. "
            "Greift erst nach den ersten drei eingestellten Anzeigen; Tageslimit (3) und Pausen bleiben."
        ),
        "value": "false",
    },
    {
        "key": SETTING_SALES_MODE,
        "category": "sales",
        "label": "Verkaufsmodus",
        "description": "private oder commercial: Gebühren in der Untergrenze und Textbaustein der Anzeigen",
        "value": SalesMode.PRIVATE.value,
    },
    {
        "key": SETTING_AUTO_PRICING,
        "category": "pricing",
        "label": "Preise automatisch senken",
        "description": (
            "true = der Tages-Check senkt Preise von eBay-Angeboten, die über die App laufen, selbst. "
            f"Wirkt erst nach {CONFIRMATIONS_REQUIRED} einzeln bestätigten Vorschlägen."
        ),
        "value": "false",
    },
    *(
        {
            "key": SETTING_PREFIX + name,
            "category": "pricing",
            "label": label,
            "description": f"{low:g} bis {high:g}",
            "value": f"{getattr(DEFAULT_RULES, name):g}",
        }
        for name, (low, high, label) in LIMITS.items()
    ),
]
DEFAULT_SETTINGS_BY_KEY = {setting["key"]: setting for setting in DEFAULT_SETTINGS}


@router.get("/", response_model=list[SettingResponse])
async def list_settings(category: str | None = None, session: AsyncSession = Depends(get_session)):
    """List all settings. Secrets only carry is_set, never a value."""
    result = await session.execute(select(AppSetting))
    existing = result.scalars().all()
    existing_keys = {setting.key for setting in existing}
    missing_defaults = [setting for setting in DEFAULT_SETTINGS if setting["key"] not in existing_keys]

    if not existing or missing_defaults:
        for setting in missing_defaults or DEFAULT_SETTINGS:
            session.add(AppSetting(**setting))
        await session.commit()
        result = await session.execute(select(AppSetting))
        existing = result.scalars().all()

    response = [
        SettingResponse(**secret, value=None, is_secret=True, is_set=env_secret(secret["key"]) is not None)
        for secret in SECRET_SETTINGS
        if not category or secret["category"] == category
    ]
    for setting in existing:
        if category and setting.category != category:
            continue
        if setting.category == "internal":
            # Zustaende wie "Scan angefordert um", keine Einstellungen.
            continue
        if setting.is_secret or setting.key in ENV_ONLY_SETTINGS:
            # Altbestand aus der Zeit vor #46: nie ausliefern.
            continue
        setting_response = SettingResponse.model_validate(setting)
        length, has_whitespace = describe_stored_value(setting.value)
        setting_response.value_length = length
        setting_response.has_whitespace = has_whitespace
        response.append(setting_response)

    return response


@router.put("/", response_model=list[SettingResponse])
async def update_settings(updates: list[SettingUpdate], session: AsyncSession = Depends(get_session)):
    """Update one or more settings."""
    previous_mode = (await load_rules(session)).sales_mode
    for update in updates:
        if update.key == SETTING_SALES_MODE and update.value not in set(SalesMode):
            raise HTTPException(status_code=400, detail="Verkaufsmodus: private oder commercial")
        if update.key in ENV_ONLY_SETTINGS:
            raise HTTPException(
                status_code=400,
                detail=f"{update.key.upper()} steht nur in backend/.env und wird nicht in der Datenbank gespeichert",
            )
        if update.key == "catawiki_scan_frequency" and update.value not in {"daily", "weekly", "off"}:
            raise HTTPException(status_code=400, detail="Catawiki-Intervall: daily, weekly oder off")
        if update.key == "ka_autopost_without_approval" and update.value not in {"true", "false"}:
            raise HTTPException(status_code=400, detail="Ohne Freigabe einstellen: true oder false")
        if update.key == SETTING_AUTO_PRICING and update.value not in {"true", "false"}:
            raise HTTPException(status_code=400, detail="Preise automatisch senken: true oder false")
        rule = update.key.removeprefix(SETTING_PREFIX)
        if update.key.startswith(SETTING_PREFIX) and rule in LIMITS:
            try:
                parse_rule(rule, update.value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        default = DEFAULT_SETTINGS_BY_KEY.get(update.key)
        if default is None:
            raise HTTPException(status_code=400, detail=f"Unbekannter Setting-Key: {update.key}")

        result = await session.execute(select(AppSetting).where(AppSetting.key == update.key))
        setting = result.scalar_one_or_none()
        if setting:
            setting.value = update.value
        else:
            session.add(AppSetting(**{**default, "value": update.value}))

    await session.flush()
    mode = (await load_rules(session)).sales_mode
    if mode is not previous_mode:
        await _switch_sales_mode(session, mode)
    await session.commit()
    return await list_settings(session=session)


async def _switch_sales_mode(session: AsyncSession, mode: SalesMode) -> None:
    """Entwuerfe mitnehmen. Freigegebene Texte aendert die App nicht hinter dem Ruecken."""
    query = select(func.count(ListingPostingJob.id)).where(ListingPostingJob.status.in_(OPEN_POSTING_STATUSES))
    open_jobs = (await session.execute(query)).scalar_one()
    if open_jobs:
        raise HTTPException(
            status_code=409,
            detail=f"Offene Einstell-Aufträge: {open_jobs}. Erst abschließen oder abbrechen, dann den Modus wechseln",
        )
    changed = await switch_drafts(session, mode)
    logger.info("sales_mode.switched", mode=mode.value, drafts=changed)


class FeeResponse(BaseModel):
    platform: str
    summary: str
    not_included: str | None
    source: str
    read_on: date


class SalesModeResponse(BaseModel):
    mode: SalesMode
    note: str
    fees: list[FeeResponse]


class SalesModesResponse(BaseModel):
    current: SalesMode
    modes: list[SalesModeResponse]
    # Laufende Anzeigen, deren Text nicht zum aktuellen Modus passt. Die App aendert sie nicht.
    running_mismatches: int


@router.get("/sales-modes", response_model=SalesModesResponse)
async def sales_modes(session: AsyncSession = Depends(get_session)):
    """Gebuehren und Textbausteine beider Modi, fuer den Vergleich vor dem Umschalten."""
    current = (await load_rules(session)).sales_mode
    running = await session.execute(
        select(Listing.body).where(Listing.status.in_((ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value)))
    )
    return SalesModesResponse(
        current=current,
        modes=[
            SalesModeResponse(
                mode=mode,
                note=NOTES[mode],
                fees=[
                    FeeResponse(
                        platform=platform,
                        summary=fee.summary,
                        not_included=fee.not_included,
                        source=fee.source,
                        read_on=fee.read_on,
                    )
                    for (fee_mode, platform), fee in FEES.items()
                    if fee_mode is mode
                ],
            )
            for mode in SalesMode
        ],
        running_mismatches=sum(1 for body in running.scalars() if text_problem(body, current)),
    )


# Berichte, deren Heartbeat bei totem Telegram auf "error" steht. Ohne
# Neuauslosung blieben sie bis zum naechsten planmaessigen Lauf rot — beim
# Wochenreport bis zu sieben Tage, mit Watchdog-Alarmen im Sechs-Stunden-Takt.
NOTIFICATION_TASKS = (
    "app.tasks.weekly_report.send_weekly_report_task",
    "app.tasks.analyze_new.send_daily_summary_task",
    "app.tasks.goal_digest.send_goal_digest_task",
)


@router.post("/test-telegram")
async def test_telegram(session: AsyncSession = Depends(get_session)):
    """Send a test message via Telegram; on success re-run reports that failed."""
    runtime_settings = await get_settings_map(["telegram_bot_token", "telegram_chat_id"])
    token = runtime_settings.get("telegram_bot_token")
    chat_id = runtime_settings.get("telegram_chat_id")

    if not token or not chat_id:
        raise HTTPException(status_code=400, detail="TELEGRAM_BOT_TOKEN (backend/.env) oder Chat ID fehlt")

    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": "LEGO Arbitrage Test - Verbindung erfolgreich!"},
        )
        if response.status_code != 200:
            raise HTTPException(status_code=500, detail=f"Telegram Fehler: {response.text}")

    failing = (
        await session.execute(
            select(TaskHeartbeat.task_name).where(
                TaskHeartbeat.task_name.in_(NOTIFICATION_TASKS),
                TaskHeartbeat.last_status == "error",
            )
        )
    ).scalars().all()
    requeued = list(failing)
    for task_name in requeued:
        celery_app.send_task(task_name)

    message = "Test-Nachricht gesendet!"
    if requeued:
        message += f" {len(requeued)} fehlgeschlagene(r) Bericht(e) werden jetzt neu gesendet."
    return {"success": True, "message": message, "requeued": requeued}
