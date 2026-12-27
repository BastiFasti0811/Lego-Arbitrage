"""Celery application configuration and task scheduling."""

import asyncio

import structlog
from celery import Celery
from celery.schedules import crontab
from celery.signals import after_setup_logger, after_setup_task_logger, task_failure, task_success

from app.config import settings
from app.liveness import BEAT_MAX_LOOP_INTERVAL
from app.logging_setup import quiet_http_client_loggers
from app.tasks import liveness_hooks

logger = structlog.get_logger()

# Worker und Beat laden dieses Modul beim Start. `--loglevel=info` hebt den
# Root-Logger auf INFO, und httpx wuerde damit jede Telegram-URL samt
# Bot-Token loggen (siehe app/logging_setup.py).
quiet_http_client_loggers()


@after_setup_logger.connect
@after_setup_task_logger.connect
def _quiet_http_clients_after_celery_logging(**kwargs) -> None:
    # Celery richtet das Logging erst nach dem Import ein. Die Level an den
    # benannten Loggern fasst es nicht an; das hier ist die Absicherung, falls
    # sich das in einer Celery-Version aendert.
    quiet_http_client_loggers()


celery_app = Celery(
    "lego_arbitrage",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=[
        "app.tasks.scrape_daily",
        "app.tasks.analyze_new",
        "app.tasks.auction_watch",
        "app.tasks.catawiki_scan",
        "app.tasks.update_inventory",
        "app.tasks.health_check",
        "app.tasks.weekly_report",
        "app.tasks.listing_pack",
        "app.tasks.goal_digest",
        "app.tasks.listing_check",
        "app.tasks.ebay_sync",
        "app.tasks.work_tasks",
    ],
)

# Celery configuration
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Europe/Berlin",
    enable_utc=True,
    task_track_started=True,
    task_time_limit=600,  # 10 minutes max per task
    task_soft_time_limit=540,  # Soft limit at 9 minutes
    worker_max_tasks_per_child=50,  # Restart worker after 50 tasks (memory)
    worker_prefetch_multiplier=1,  # One task at a time per worker
    # Liveness for the Compose healthchecks (app/liveness.py): beat touches its
    # alive file on every tick, so it must wake up at least once a minute.
    beat_scheduler="app.tasks.liveness_hooks:LivenessScheduler",
    beat_max_loop_interval=BEAT_MAX_LOOP_INTERVAL,
)
liveness_hooks.install(celery_app)

# ── Scheduled Tasks (Celery Beat) ────────────────────────
celery_app.conf.beat_schedule = {
    # Full scrape every 6 hours
    "scrape-all-sets": {
        "task": "app.tasks.scrape_daily.scrape_all_watched_sets",
        "schedule": crontab(minute=0, hour="*/6"),
        "options": {"queue": "scraping"},
    },
    # Kleinanzeigen-only offer lane over the watchlist (2h cadence, aborts on block)
    "scrape-kleinanzeigen-watched": {
        "task": "app.tasks.scrape_daily.scrape_kleinanzeigen_watched",
        "schedule": crontab(minute=10, hour="*/2"),
        "options": {"queue": "scraping"},
    },
    # Analyze new offers every 30 minutes
    "analyze-new-offers": {
        "task": "app.tasks.analyze_new.analyze_new_offers",
        "schedule": crontab(minute="*/30"),
        "options": {"queue": "analysis"},
    },
    # Daily summary at 20:00 Berlin time
    "daily-summary": {
        "task": "app.tasks.analyze_new.send_daily_summary_task",
        "schedule": crontab(minute=0, hour=20),
        "options": {"queue": "notifications"},
    },
    # Refresh UVP/EOL metadata once per day from LEGO.com + BrickMerge
    "refresh-known-set-metadata": {
        "task": "app.tasks.scrape_daily.refresh_known_set_metadata",
        "schedule": crontab(minute=15, hour=4),
        "options": {"queue": "scraping"},
    },
    # Re-evaluate watched auction lots every morning
    "refresh-auction-watchlist": {
        "task": "app.tasks.auction_watch.refresh_auction_watchlist",
        "schedule": crontab(minute=20, hour=8),
        "options": {"queue": "analysis"},
    },
    # Scan configured auction-source categories once per day
    "scan-catawiki-categories": {
        "task": "app.tasks.catawiki_scan.scan_configured_categories",
        "schedule": crontab(minute=40, hour=8),
        "options": {"queue": "scraping"},
    },
    # Weekly Telegram report — dead-man switch for the whole pipeline (Sunday 18:00)
    "weekly-report": {
        "task": "app.tasks.weekly_report.send_weekly_report_task",
        "schedule": crontab(minute=0, hour=18, day_of_week=0),
        "options": {"queue": "notifications"},
    },
    # Wochen-Digest: Zielzahlen der Vorwoche (Monday 07:50, vor dem Montags-Paket)
    "goal-digest": {
        "task": "app.tasks.goal_digest.send_goal_digest_task",
        "schedule": crontab(minute=50, hour=7, day_of_week=1),
        "options": {"queue": "notifications"},
    },
    # Montags-Paket: 5 fertige Inserate der Woche (Monday 08:00, ADR 0002: nur vorbereitet)
    "listing-pack": {
        "task": "app.tasks.listing_pack.send_listing_pack_task",
        "schedule": crontab(minute=0, hour=8, day_of_week=1),
        "options": {"queue": "notifications"},
    },
    # Listing-Tages-Check: Preisvorschlaege, Schmerzgrenze, Verkaufs-Leichen (daily 08:05,
    # nach Wochen-Digest und Montags-Paket; ADR 0002: nur Vorschlaege)
    "listing-check": {
        "task": "app.tasks.listing_check.run_listing_check_task",
        "schedule": crontab(minute=5, hour=8),
        "options": {"queue": "notifications"},
    },
    # Update inventory valuations every 6 hours (offset from scraping)
    "update-inventory": {
        "task": "app.tasks.update_inventory.update_inventory_valuations",
        "schedule": crontab(minute=30, hour="*/6"),
        "options": {"queue": "analysis"},
    },
    # eBay-Verkaufsabgleich: auf eBay Verkauftes ins Inventar, anderswo Verkauftes
    # auf eBay beenden (Nachtrag ADR 0002). Ohne eBay-Zugangsdaten ein No-op.
    "ebay-sync-sales": {
        "task": "app.tasks.ebay_sync.sync_ebay_sales_task",
        "schedule": crontab(minute="7,37"),
        "options": {"queue": "notifications"},
    },
    # Aufgabenliste nachziehen, auch wenn niemand die Startseite oeffnet (90-Tage-Pruefung)
    "sync-work-tasks": {
        "task": "app.tasks.work_tasks.sync_work_tasks_task",
        "schedule": crontab(minute="10,40"),
        "options": {"queue": "notifications"},
    },
    # Pipeline-health watchdog every hour (alerts on stale/failing tasks)
    "pipeline-health-check": {
        "task": "app.tasks.health_check.check_pipeline_health",
        "schedule": crontab(minute=15),
        "options": {"queue": "analysis"},
    },
}


# ── Task Heartbeat Signals ───────────────────────────────
# Automatically record every task's run/success so the pipeline-health
# watchdog can detect silent failures. Importing the heartbeat service here
# would create no cycle (it never imports celery_app), but we import lazily
# inside the handler to keep worker startup order robust.
def _record(sender, *, success: bool, detail: object | None) -> None:
    try:
        name = getattr(sender, "name", None)
        if not name:
            return
        from app.services.heartbeat import record_heartbeat

        asyncio.run(record_heartbeat(name, success=success, detail=detail))
    except Exception as exc:  # noqa: BLE001 — never let heartbeat tracking break a task
        logger.warning("heartbeat.signal_failed", error=str(exc))


@task_success.connect
def _on_task_success(sender=None, result=None, **kwargs) -> None:
    _record(sender, success=True, detail=result)


@task_failure.connect
def _on_task_failure(sender=None, exception=None, **kwargs) -> None:
    _record(sender, success=False, detail=exception)
