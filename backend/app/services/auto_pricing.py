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

from app.models.listing import PriceChangeSource
from app.services.ebay_api import EbayClient, EbayConfig, EbayError, is_configured
from app.services.ebay_listing import is_api_listing, push_price
from app.services.listing_check import CheckPlan
from app.services.listing_rules import apply_price_change
from app.services.pricing_rules import PricingRules

logger = structlog.get_logger()


def ebay_client() -> EbayClient:
    """Eigene Funktion, damit Tests sie ersetzen koennen."""
    return EbayClient(EbayConfig.from_settings(), confirmed=True)


async def apply_automatic_drops(session: AsyncSession, plan: CheckPlan, now: datetime, rules: PricingRules) -> None:
    """Verschiebt ausgefuehrte Vorschlaege von `plan.suggestions` nach `plan.applied`."""
    pairs = [(item, listing) for item, listing in plan.new_pairs if is_api_listing(listing)]
    if not pairs or not is_configured():
        return
    for item, listing in pairs:
        price, reason = listing.suggested_price, listing.suggestion_reason
        try:
            async with ebay_client() as client:
                await push_price(listing, item, price, client)
        except EbayError as exc:
            logger.warning("auto_pricing.failed", listing_id=listing.id, error=exc.detail)
            continue
        old_price = listing.current_price
        change = apply_price_change(
            listing, price, now, reason=f"Automatik: {reason}", source=PriceChangeSource.AUTO, rules=rules
        )
        session.add(change)
        # Je Angebot speichern: bricht der Lauf ab, stimmt die App trotzdem mit eBay ueberein.
        await session.commit()
        entry = next(entry for entry in plan.suggestions if entry.listing_id == listing.id)
        plan.suggestions.remove(entry)
        plan.applied.append(entry)
        logger.info("auto_pricing.applied", listing_id=listing.id, old=old_price, new=price)
