"""Sendungsnummer zu einer eBay-Bestellung melden (Fulfillment API, #49).

`createShippingFulfillment` markiert die Bestellung als versendet und zeigt dem
Kaeufer die Sendungsnummer. Felder und Zeichenregeln nach der OpenAPI-Spec
v1.20.7 (abgerufen 25.12.2026). Ob eBay eine doppelte Meldung ablehnt, steht dort
nicht; deshalb fragt der Ablauf vorher ab, was zur Bestellung schon gemeldet ist.
Ein zweiter Versuch nach einem Timeout ist damit gefahrlos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import structlog

from app.models.listing import Listing, ListingStatus
from app.services.ebay_api import EbayClient, EbayInputError
from app.services.ebay_listing import is_api_listing, order_cancelled, orders_since

logger = structlog.get_logger()

# Schreibweise aus eBays ShippingCarrierCodeType. DHL Paket hat dort keinen
# eigenen Code; "DHL" ist der naechstliegende.
Carrier = Literal["DHL", "Hermes", "DPD", "GLS", "DeutschePost", "Other"]


@dataclass(frozen=True)
class TrackingResult:
    status: Literal["uploaded", "already_there"]
    order_id: str
    tracking_number: str


def clean_tracking_number(value: str) -> str:
    """eBay nimmt nur Buchstaben und Ziffern; Leerzeichen und Bindestriche vom Etikett fallen weg."""
    number = re.sub(r"[\s-]", "", value)
    if not re.fullmatch(r"[A-Za-z0-9]+", number):
        raise EbayInputError("Die Sendungsnummer darf nur Buchstaben und Ziffern enthalten")
    return number


def _own_lines(order: dict, sku: str) -> list[dict]:
    return [line for line in order.get("lineItems") or [] if line.get("sku") == sku]


async def _find_order(listing: Listing, client: EbayClient, order_id: str | None) -> dict:
    if order_id:
        order = await client.get_order(order_id)
        if order is None or not _own_lines(order, listing.ebay_sku):
            raise EbayInputError(f"Bestellung {order_id} gehört nicht zu diesem eBay-Angebot")
        if order_cancelled(order):
            raise EbayInputError(f"Bestellung {order_id} ist storniert")
        return order
    orders = [
        order
        for order in await client.orders_modified_since(orders_since([listing], datetime.now(UTC)))
        if _own_lines(order, listing.ebay_sku) and not order_cancelled(order)
    ]
    if not orders:
        raise EbayInputError("Keine eBay-Bestellung zu diesem Angebot gefunden")
    if len(orders) > 1:
        numbers = ", ".join(sorted(str(order["orderId"]) for order in orders))
        raise EbayInputError(f"Mehrere Bestellungen zu diesem Angebot — bitte Bestellnummer angeben: {numbers}")
    return orders[0]


async def upload_tracking(
    listing: Listing, client: EbayClient, *, tracking_number: str, carrier: Carrier, order_id: str | None = None
) -> TrackingResult:
    """Sendungsnummer melden. Steht sie schon an der Bestellung, passiert nichts."""
    if not is_api_listing(listing) or listing.status == ListingStatus.DRAFT.value:
        raise EbayInputError("Dieses Listing wurde nicht über die eBay-API eingestellt")
    number = clean_tracking_number(tracking_number)
    order_id = (order_id or "").strip() or None
    body = {"shippingCarrierCode": carrier, "trackingNumber": number}
    # Vor dem ersten Lesen: Der Testmodus bleibt ohne Netz.
    client.guard_write("Sendungsnummer", {"sku": listing.ebay_sku, "orderId": order_id, **body})

    order = await _find_order(listing, client, order_id)
    order_id = str(order["orderId"])
    lines = _own_lines(order, listing.ebay_sku)
    line_ids = {line["lineItemId"] for line in lines}
    for shipment in await client.shipping_fulfillments(order_id):
        shipped = {line.get("lineItemId") for line in shipment.get("lineItems") or []}
        existing = shipment.get("shipmentTrackingNumber")
        if not existing or (shipped and not shipped & line_ids):
            continue
        if existing.casefold() != number.casefold():
            raise EbayInputError(
                f"Bestellung {order_id} hat auf eBay schon die Sendungsnummer {existing} — bitte direkt in eBay ändern"
            )
        logger.info("ebay.tracking_already_there", listing_id=listing.id, order_id=order_id)
        return TrackingResult("already_there", order_id, number)

    body["lineItems"] = [{"lineItemId": x["lineItemId"], "quantity": int(x.get("quantity") or 1)} for x in lines]
    await client.create_shipping_fulfillment(order_id, body)
    logger.info("ebay.tracking_uploaded", listing_id=listing.id, order_id=order_id, carrier=carrier)
    return TrackingResult("uploaded", order_id, number)
