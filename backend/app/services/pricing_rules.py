"""Preisregeln als Parameter (#48): Vorgaben, erlaubte Bereiche, Laden aus `app_settings`.

Gerechnet wird in `listing_rules.py` und `listing_prepare.py`. Tage und Prozent
der Senkung stehen zusaetzlich je Listing (`check_interval_days`,
`price_drop_percent`); die Werte hier sind ihre Vorgabe fuer neue Listings.
"""

import math
from dataclasses import dataclass, fields

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.listing import ListingPriceChange, PriceChangeSource
from app.models.settings import AppSetting
from app.runtime_settings import as_bool
from app.services.sales_mode import SETTING_SALES_MODE, SalesMode

logger = structlog.get_logger()

SETTING_AUTO_PRICING = "auto_pricing"
SETTING_PREFIX = "pricing_"
# So viele Preisvorschlaege bestaetigt Sebastian einzeln, bevor der Schalter wirkt.
# Bewusst keine Einstellung.
CONFIRMATIONS_REQUIRED = 20


@dataclass(frozen=True)
class PricingRules:
    first_drop_days: int = 21
    drop_percent: float = 5.0
    days_between_drops: int = 7
    max_drops: int = 6
    min_sample: int = 5
    start_discount_percent: float = 5.0
    round_step: float = 1.0
    min_margin_percent: float = 10.0
    # Bestimmt die Gebuehren in der Kosten-Untergrenze und den Textbaustein (#51).
    sales_mode: SalesMode = SalesMode.PRIVATE


DEFAULT_RULES = PricingRules()

# Feld -> (kleinster, groesster Wert, Beschriftung)
LIMITS: dict[str, tuple[float, float, str]] = {
    "first_drop_days": (1, 365, "Erste Senkung nach Tagen"),
    "drop_percent": (0, 50, "Senkung in Prozent"),
    "days_between_drops": (7, 365, "Tage zwischen zwei Senkungen"),
    "max_drops": (0, 50, "Höchstzahl Senkungen je Anzeige"),
    "min_sample": (5, 100, "Mindestzahl Verkäufe für den Startpreis"),
    "start_discount_percent": (0, 50, "Sicherheitsabschlag Startpreis in Prozent"),
    "round_step": (0.01, 50, "Rundung auf volle Euro-Schritte"),
    "min_margin_percent": (0, 500, "Mindestmarge auf den Einkaufswert in Prozent"),
}
_TYPES = {field.name: field.type for field in fields(PricingRules)}


def parse_rule(name: str, raw: str | None) -> float | int:
    """Wert einer Einstellung, ValueError mit lesbarem Text ausserhalb der Grenzen."""
    low, high, label = LIMITS[name]
    try:
        value = float((raw or "").strip().replace(",", "."))
    except ValueError:
        value = math.nan
    whole = _TYPES[name] is int
    if not low <= value <= high or (whole and not value.is_integer()):
        kind = "ganze Zahl" if whole else "Zahl"
        raise ValueError(f"{label}: {kind} von {low:g} bis {high:g}")
    return int(value) if whole else value


@dataclass(frozen=True)
class AutoPricing:
    """Ob der Tages-Check selbst senken darf."""

    enabled: bool = False
    confirmed: int = 0
    required: int = CONFIRMATIONS_REQUIRED

    @property
    def active(self) -> bool:
        return self.enabled and self.confirmed >= self.required


async def load_rules(session: AsyncSession) -> PricingRules:
    keys = [SETTING_SALES_MODE, *(SETTING_PREFIX + name for name in LIMITS)]
    rows = await session.execute(select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(keys)))
    values = {}
    for key, raw in rows.all():
        name = key.removeprefix(SETTING_PREFIX)
        try:
            values[name] = SalesMode(raw) if key == SETTING_SALES_MODE else parse_rule(name, raw)
        except ValueError as exc:  # von Hand in der DB verstellt: Vorgabe nehmen
            logger.warning("pricing.invalid_setting", key=key, error=str(exc))
    return PricingRules(**values)


async def load_auto_pricing(session: AsyncSession) -> AutoPricing:
    enabled = await session.execute(select(AppSetting.value).where(AppSetting.key == SETTING_AUTO_PRICING))
    confirmed = await session.execute(
        select(func.count())
        .select_from(ListingPriceChange)
        .where(ListingPriceChange.source == PriceChangeSource.SUGGESTION.value)
    )
    return AutoPricing(enabled=as_bool(enabled.scalar_one_or_none()), confirmed=confirmed.scalar_one())
