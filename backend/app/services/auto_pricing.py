"""Neue Preisvorschlaege des Tages-Checks auf eBay selbst ausfuehren (#48).

Laeuft nur mit dem Schalter `auto_pricing` und nach 20 von Sebastian einzeln
bestaetigten Vorschlaegen (`AutoPricing.active`, prueft der Aufrufer). Der Schalter
ist seine Bestaetigung fuer den eBay-Client; `EBAY_DRY_RUN` sperrt weiterhin.

Nur Angebote, die ueber die Sell API laufen. Auf Kleinanzeigen kann die App keinen
Preis aendern, dort bleibt es beim Vorschlag. Dasselbe gilt, wenn eBay ablehnt.
"""

from datetime import datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import InventoryItem, InventoryStatus
from app.models.listing import Listing, ListingStatus, PriceChangeSource
from app.services.ebay_api import EbayClient, EbayConfig, EbayError, is_configured
from app.services.ebay_listing import is_api_listing, push_price
from app.services.listing_check import CheckEntry, CheckPlan
from app.services.listing_lock import lock_listing
from app.services.listing_rules import apply_price_change, clear_suggestion, cost_floor, evaluate_drop, is_snoozed
from app.services.pricing_rules import PricingRules, load_auto_pricing, load_rules
from app.services.shipping import shipping_cost_for

logger = structlog.get_logger()


def ebay_client() -> EbayClient:
    """Eigene Funktion, damit Tests sie ersetzen koennen."""
    return EbayClient(EbayConfig.from_settings(), confirmed=True)


async def apply_automatic_drops(session: AsyncSession, plan: CheckPlan, now: datetime) -> None:
    """Verschiebt ausgefuehrte Vorschlaege von `plan.suggestions` nach `plan.applied`.

    Zwischen Planung und eBay-Aufruf kann Sebastian klicken oder ein zweiter Lauf
    schneller sein. Deshalb wird jede Zeile direkt vor dem Aufruf gesperrt, neu
    geladen und noch einmal geprueft. Der Commit gibt die Sperre wieder frei, auch
    ohne Aenderung: ein Rollback liesse die geladenen Objekte verfallen."""
    pairs = [(item.id, listing.id) for item, listing in plan.new_pairs if is_api_listing(listing)]
    if not pairs or not is_configured():
        return
    entries = {entry.listing_id: entry for entry in plan.suggestions}
    for item_id, listing_id in pairs:
        entry = entries[listing_id]
        item, listing = await lock_listing(session, item_id, listing_id)
        if not (await load_auto_pricing(session)).active:  # waehrend des Laufs abgeschaltet
            await session.commit()
            return
        rules = await load_rules(session)
        if not await _still_valid(session, item, listing, entry, now, rules):
            # Auch nicht mehr melden: die Zeile in der Nachricht waere ueberholt.
            plan.suggestions.remove(entry)
            await session.commit()
            logger.info("auto_pricing.outdated", listing_id=listing_id)
            continue
        price, reason, old_price = listing.suggested_price, listing.suggestion_reason, listing.current_price
        try:
            async with ebay_client() as client:
                await push_price(listing, item, price, client)
        except EbayError as exc:
            await session.commit()
            entry.auto_error = exc.detail
            logger.warning("auto_pricing.failed", listing_id=listing_id, error=exc.detail)
            continue
        change = apply_price_change(
            listing, price, now, reason=f"Automatik: {reason}", source=PriceChangeSource.AUTO, rules=rules
        )
        session.add(change)
        # Je Angebot speichern: bricht der Lauf ab, stimmt die App trotzdem mit eBay ueberein.
        await session.commit()
        plan.suggestions.remove(entry)
        plan.applied.append(entry)
        logger.info("auto_pricing.applied", listing_id=listing_id, old=old_price, new=price)


async def _still_valid(
    session: AsyncSession,
    item: InventoryItem | None,
    listing: Listing | None,
    entry: CheckEntry,
    now: datetime,
    rules: PricingRules,
) -> bool:
    """Gilt der geplante Vorschlag fuer die gesperrten Zeilen noch genau so?

    Einen offenen Vorschlag, den die Regel so nicht mehr macht, zieht das hier
    zurueck. Der Termin bleibt, der naechste Tages-Check rechnet neu."""
    if item is None or listing is None or listing.suggested_price is None or is_snoozed(listing, now):
        return False
    if (
        item.status == InventoryStatus.HOLDING.value
        and listing.status == ListingStatus.ACTIVE.value
        and is_api_listing(listing)
        and (listing.current_price, listing.suggested_price) == (entry.current_price, entry.suggested_price)
    ):
        costs = cost_floor(item, listing.platform, await shipping_cost_for(session, item, listing.current_price), rules)
        suggestion = evaluate_drop(listing, now, costs=costs, rules=rules).suggestion
        if suggestion is not None and suggestion.price == listing.suggested_price:
            return True
    clear_suggestion(listing)
    return False
