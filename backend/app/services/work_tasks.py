"""Aufgabenliste: welche Aufgaben offen sind und was sie beendet (#50).

Aufgaben folgen aus dem Bestand. `sync_tasks` vergleicht den Sollstand mit den offenen
Zeilen: Neues wird angelegt, Hinfaelliges geschlossen. Wer eine Anzeige beendet oder
einen Preis bestaetigt, muss deshalb keine Aufgabe abhaken.

Von Hand schliessen lassen sich nur die beiden Arten, deren Erledigung man dem Bestand
nicht ansieht: Kaeufernachrichten und die 90-Tage-Pruefung. Deren Antwort haelt die App
fest, mehr nicht: kein Verkauf, kein Buendeln, keine neue Anzeige.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_event import AuditEntity
from app.models.base import Actor
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import ListingPlatform, ListingStatus
from app.models.work_task import ReviewResolution, TaskKind, TaskStatus, WorkTask
from app.services.listing_check import item_label
from app.services.listing_rules import as_utc
from app.services.pricing_rules import load_rules
from app.services.sales_cockpit import posting_tasks
from app.services.sales_mode import SalesMode

REVIEW_AFTER_DAYS = 90
RUNNING = (ListingStatus.ACTIVE.value, ListingStatus.PAUSED.value)
MANUAL_KINDS = (TaskKind.PRUEFUNG_90D.value, TaskKind.NACHRICHT_ANSEHEN.value)

PRIORITY_DOUBLE_SALE = 1  # verkauft, aber anderswo noch zu kaufen
PRIORITY_PRICE = 2
PRIORITY_NORMAL = 3
PRIORITY_INCOMPLETE = 4  # Entwurf, dem noch etwas fehlt (ka_handover.missing_parts)

_LOCK_KEY = 5_000_050  # pg_advisory_xact_lock, nur fuer diese Tabelle


class TaskAnswerError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ── Regeln (rein, ohne DB) ──────────────────────────────────────────


@dataclass(frozen=True)
class TaskSpec:
    kind: TaskKind
    entity_type: AuditEntity
    entity_id: int
    item_id: int
    payload: dict
    priority: int
    due_at: datetime | None = None  # None: ab dem Anlegen faellig

    @property
    def key(self) -> tuple[str, str, int]:
        return self.kind.value, self.entity_type.value, self.entity_id


def first_listed_on(item) -> date | None:
    return min((x.listed_at for x in item.listings if x.listed_at is not None), default=None)


def review_due_on(item, answered_at: datetime | None) -> date | None:
    """Wann die 90-Tage-Pruefung faellig ist. None: nicht im Bestand oder nie inseriert.

    Gezaehlt wird ab der ersten Anzeige, nicht ab dem Kauf: Ein Set im Keller, das nie
    angeboten wurde, ist gelagert und nicht unverkaeuflich. Neu-Einstellen setzt die Frist
    nicht zurueck, eine Antwort schon."""
    listed_on = first_listed_on(item)
    if item.status != InventoryStatus.HOLDING.value or listed_on is None:
        return None
    start = max(listed_on, as_utc(answered_at).date()) if answered_at else listed_on
    return start + timedelta(days=REVIEW_AFTER_DAYS)


def _listing_spec(kind: TaskKind, item, listing, priority: int, due_at=None, **extra) -> TaskSpec:
    payload = {
        "label": item_label(item),
        "platform": listing.platform,
        "url": listing.url,
        "price": listing.current_price,
        **extra,
    }
    return TaskSpec(kind, AuditEntity.LISTING, listing.id, item.id, payload, priority, due_at)


def _tasks_for_sold(item) -> list[TaskSpec]:
    kinds = {
        ListingPlatform.KLEINANZEIGEN.value: TaskKind.KLEINANZEIGEN_ENTFERNEN,
        ListingPlatform.EBAY.value: TaskKind.EBAY_BEENDEN,
    }
    return [
        _listing_spec(kinds[x.platform], item, x, PRIORITY_DOUBLE_SALE, sold_via=item.sell_platform)
        for x in item.listings
        if x.status in RUNNING
    ]


def _tasks_for_holding(item, now: datetime, answered_at: datetime | None, sales_mode: SalesMode) -> list[TaskSpec]:
    specs = []
    # Dieselbe Regel wie im Verkaufs-Cockpit: kein Einstellen neben einer laufenden Anzeige.
    to_post = {task.listing_id: task for task in posting_tasks([item], sales_mode)}
    for listing in item.listings:
        if listing.status == ListingStatus.ACTIVE.value and listing.suggested_price is not None:
            specs.append(
                _listing_spec(
                    TaskKind.PREIS_BESTAETIGEN,
                    item,
                    listing,
                    PRIORITY_PRICE,
                    # "Spaeter" verschiebt die Faelligkeit, die Aufgabe bleibt offen.
                    as_utc(listing.snoozed_until) or as_utc(listing.suggestion_at),
                    suggested_price=listing.suggested_price,
                    reason=listing.suggestion_reason,
                )
            )
        elif listing.id in to_post:
            missing = to_post[listing.id].missing
            priority = PRIORITY_INCOMPLETE if missing else PRIORITY_NORMAL
            specs.append(_listing_spec(TaskKind.KLEINANZEIGEN_EINSTELLEN, item, listing, priority, missing=missing))

    review_on = review_due_on(item, answered_at)
    if review_on is not None and review_on <= now.date():
        payload = {"label": item_label(item), "listed_since": first_listed_on(item).isoformat()}
        due_at = datetime.combine(review_on, time(), tzinfo=UTC)
        specs.append(
            TaskSpec(
                TaskKind.PRUEFUNG_90D, AuditEntity.INVENTORY_ITEM, item.id, item.id, payload, PRIORITY_NORMAL, due_at
            )
        )
    return specs


def plan_tasks(
    items, now: datetime, answers: dict[int, WorkTask], sales_mode: SalesMode = SalesMode.PRIVATE
) -> dict[tuple, TaskSpec]:
    """Sollstand der abgeleiteten Aufgaben. `answers`: letzte beantwortete Pruefung je Artikel."""
    specs: list[TaskSpec] = []
    for item in items:
        if item.status == InventoryStatus.SOLD.value:
            specs += _tasks_for_sold(item)
        elif item.status == InventoryStatus.HOLDING.value:
            answer = answers.get(item.id)
            specs += _tasks_for_holding(item, now, answer.closed_at if answer else None, sales_mode)
    return {spec.key: spec for spec in specs}


# ── Datenbank ───────────────────────────────────────────────────────


@dataclass
class SyncResult:
    items: list[InventoryItem] = field(default_factory=list)  # der Bestand, auf dem der Abgleich beruht
    open_tasks: list[WorkTask] = field(default_factory=list)
    answers: dict[int, WorkTask] = field(default_factory=dict)
    opened: int = 0
    closed: int = 0


async def lock_tasks(session: AsyncSession) -> None:
    """Abgleich (Startseite, Celery) und Antworten laufen nacheinander. SQLite schreibt ohnehin einzeln."""
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(select(func.pg_advisory_xact_lock(_LOCK_KEY)))


async def load_items(session: AsyncSession) -> list[InventoryItem]:
    rows = await session.execute(
        select(InventoryItem).where(
            InventoryItem.status.in_((InventoryStatus.HOLDING.value, InventoryStatus.SOLD.value))
        )
    )
    return list(rows.scalars())


async def _load_answers(session: AsyncSession) -> dict[int, WorkTask]:
    rows = await session.execute(
        select(WorkTask)
        .where(
            WorkTask.kind == TaskKind.PRUEFUNG_90D.value,
            WorkTask.status == TaskStatus.DONE.value,
            WorkTask.resolution.is_not(None),
        )
        .order_by(WorkTask.closed_at)
    )
    return {task.entity_id: task for task in rows.scalars()}  # die juengste gewinnt


async def sync_tasks(session: AsyncSession, now: datetime) -> SyncResult:
    """Offene Aufgaben an den Bestand angleichen. Committet nicht.

    Der Bestand wird erst unter der Sperre geladen. Sonst schloesse ein wartender
    Abgleich mit altem Stand, was der vorige gerade angelegt hat."""
    await lock_tasks(session)
    result = SyncResult(items=await load_items(session), answers=await _load_answers(session))
    wanted = plan_tasks(result.items, now, result.answers, (await load_rules(session)).sales_mode)
    rows = await session.execute(select(WorkTask).where(WorkTask.status == TaskStatus.OPEN.value))
    for task in rows.scalars():
        spec = wanted.pop((task.kind, task.entity_type, task.entity_id), None)
        if spec is not None:
            task.payload = spec.payload
            task.priority = spec.priority
            if spec.due_at is not None and as_utc(task.due_at) != spec.due_at:
                task.due_at = spec.due_at
            result.open_tasks.append(task)
        elif task.kind == TaskKind.NACHRICHT_ANSEHEN.value:
            result.open_tasks.append(task)  # kommt von aussen, nur ein Mensch schliesst sie
        else:
            _close(task, now, Actor.SYSTEM)
            result.closed += 1
    for spec in wanted.values():
        task = WorkTask(
            kind=spec.kind.value,
            entity_type=spec.entity_type.value,
            entity_id=spec.entity_id,
            item_id=spec.item_id,
            payload=spec.payload,
            priority=spec.priority,
            status=TaskStatus.OPEN.value,
            due_at=spec.due_at or now,
        )
        session.add(task)
        result.open_tasks.append(task)
        result.opened += 1
    await session.flush()
    result.open_tasks.sort(key=lambda t: _sort_key(t, now))
    return result


def _sort_key(task: WorkTask, now: datetime) -> tuple:
    due_at = as_utc(task.due_at)
    # Beim Einstellen ist due_at nur der Abgleich, der die Aufgabe angelegt hat: Der Preis zaehlt.
    rank = datetime.min.replace(tzinfo=UTC) if task.kind == TaskKind.KLEINANZEIGEN_EINSTELLEN.value else due_at
    return due_at > now, task.priority, rank, -(task.payload.get("price") or 0), task.id


def _close(task: WorkTask, now: datetime, actor: Actor, resolution: str | None = None) -> None:
    task.status = TaskStatus.DONE.value
    task.closed_at = now
    task.closed_by = actor.value
    task.resolution = resolution


async def answer_task(session: AsyncSession, task_id: int, resolution: ReviewResolution | None, now: datetime) -> None:
    """Aufgabe von Hand schliessen. Committet nicht."""
    await lock_tasks(session)
    task = await session.get(WorkTask, task_id)
    if task is None:
        raise TaskAnswerError(404, "Aufgabe nicht gefunden")
    if task.status != TaskStatus.OPEN.value:
        raise TaskAnswerError(409, "Aufgabe ist schon erledigt")
    if task.kind not in MANUAL_KINDS:
        raise TaskAnswerError(409, "Diese Aufgabe schließt sich selbst, sobald sie im Bestand erledigt ist")
    is_review = task.kind == TaskKind.PRUEFUNG_90D.value
    if is_review != (resolution is not None):
        choice_missing = "Bitte weiter warten, bündeln oder anderes Portal wählen"
        raise TaskAnswerError(400, choice_missing if is_review else "Hier gibt es keine Auswahl")
    _close(task, now, Actor.HUMAN, resolution.value if resolution else None)
