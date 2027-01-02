"""Offizielles Set-Bild: holen, aufbereiten, im Anzeigentext kennzeichnen (#53).

Kennzeichnung steht im Text und nicht im Bild: eBay verbietet Text und
Wasserzeichen auf Fotos (Bilderstandards, gelesen 24.12.2026).
"""

import asyncio
import io
import re

from PIL import Image

from app.domain.photos import allows_official_image, official_photo, own_photos
from app.imaging import open_image, square_on_white
from app.models.inventory import InventoryItem
from app.models.listing import Listing, ListingPlatform
from app.services.catalog import CatalogError, CatalogImage, CatalogNotFoundError, CatalogProvider
from app.services.listing_rules import KA_BODY_MAX

JPEG_QUALITY = 88

_NOTE_START = "Hinweis: Das letzte Bild ist ein offizielles Produktbild"
_NOTE = re.compile(rf"{re.escape(_NOTE_START)}[^\n]*")


def _to_listing_jpeg(content: bytes) -> bytes:
    try:
        with open_image(io.BytesIO(content)) as source:
            image = square_on_white(source)
    except (OSError, Image.DecompressionBombError) as exc:
        raise CatalogError("Der Katalog hat kein lesbares Bild geliefert") from exc
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


async def fetch_official_image(catalog: CatalogProvider, set_number: str) -> tuple[bytes, CatalogImage]:
    """Fertiges Listing-JPEG samt Herkunft."""
    catalog_set = await catalog.get_set(set_number)
    if not catalog_set.images:
        raise CatalogNotFoundError(f"{catalog_set.source} hat kein Bild zu {catalog_set.set_number}")
    image = catalog_set.images[0]
    content = await catalog.download_image(image)
    return await asyncio.to_thread(_to_listing_jpeg, content), image


def split_image_note(body: str) -> tuple[str, str]:
    """Anzeigentext ohne Hinweis und der Hinweis selbst (leer, wenn keiner drinsteht)."""
    match = _NOTE.search(body)
    if match is None:
        return body, ""
    # Leerraum vor jedem Hinweis faellt mit weg. Per rstrip, nicht im Muster: das liefe quadratisch.
    *before, rest = _NOTE.split(body)
    return "".join(part.rstrip() for part in before) + rest, match.group().strip()


def with_image_note(body: str | None, item: InventoryItem, platform: str) -> str | None:
    """Anzeigentext mit genau dem Hinweis, der zu den Bildern der Anzeige passt.

    Mehrfach anwendbar: ein vorhandener Hinweis wird ersetzt oder entfernt.
    Kuerzt nie: Am Textende stehen Kennzeichnung und Rechtstexte (#91). Was dadurch zu lang
    wird, meldet `length_problem`."""
    if not body:
        return body
    text, _ = split_image_note(body)
    photo = official_photo(item)
    if photo is None or not own_photos(item) or not allows_official_image(item.condition, platform):
        return text
    return f"{text.rstrip()}\n\n{_NOTE_START} (Quelle: {photo.source}), kein Foto des angebotenen Artikels."


def sync_image_note(listing: Listing, item: InventoryItem) -> None:
    listing.body = with_image_note(listing.body, item, listing.platform)


def length_problem(listing: Listing, item: InventoryItem) -> str | None:
    """Warum der Text samt Bildhinweis nicht in das Feld von Kleinanzeigen passt, sonst None."""
    if listing.platform != ListingPlatform.KLEINANZEIGEN.value:
        return None
    length = len(with_image_note(listing.body, item, listing.platform) or "")
    if length <= KA_BODY_MAX:
        return None
    return f"Der Text ist zu lang: {length} Zeichen, Kleinanzeigen nimmt höchstens {KA_BODY_MAX} — bitte kürzen"
