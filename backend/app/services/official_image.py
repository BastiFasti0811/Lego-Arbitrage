"""Offizielles Set-Bild: holen, aufbereiten, im Anzeigentext kennzeichnen (#53).

Kennzeichnung steht im Text und nicht im Bild: eBay verbietet Text und
Wasserzeichen auf Fotos (Bilderstandards, gelesen 24.12.2026).
"""

import asyncio
import io
import re

from PIL import Image

from app.domain.photos import allows_official_image, official_photo, own_photos
from app.imaging import square_on_white
from app.models.inventory import InventoryItem
from app.models.listing import Listing, ListingPlatform
from app.services.catalog import CatalogError, CatalogImage, CatalogNotFoundError, CatalogProvider
from app.services.listing_rules import KA_BODY_MAX
from app.services.sales_mode import split_sales_note

JPEG_QUALITY = 88

_NOTE_START = "Hinweis: Das letzte Bild ist ein offizielles Produktbild"
_NOTE = re.compile(rf"\s*{re.escape(_NOTE_START)}[^\n]*")


def _to_listing_jpeg(content: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(content)) as source:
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
    return _NOTE.sub("", body), match.group().strip() if match else ""


def _make_room(text: str, note: str) -> str:
    """Text am Ende kuerzen, wenn erst der Hinweis ihn ueber die Kleinanzeigen-Grenze hebt.

    Ein schon ohne Hinweis zu langer Text bleibt: den lehnt der Einstell-Auftrag mit Meldung ab."""
    room = KA_BODY_MAX - len(note)
    if len(text) <= room or len(text) > KA_BODY_MAX:
        return text
    return text[: room - 2].rsplit(None, 1)[0] + " …"


def with_image_note(body: str | None, item: InventoryItem, platform: str, *, shorten: bool = True) -> str | None:
    """Anzeigentext mit genau dem Hinweis, der zu den Bildern der Anzeige passt.

    Mehrfach anwendbar: ein vorhandener Hinweis wird ersetzt oder entfernt.
    `shorten=False` laesst einen zu langen Text stehen; der Einstell-Auftrag lehnt ihn ab."""
    if not body:
        return body
    text, _ = split_image_note(body)
    photo = official_photo(item)
    if photo is None or not own_photos(item) or not allows_official_image(item.condition, platform):
        return text
    # Der Baustein zum Verkaufsmodus steht vor dem Hinweis und wird nie mitgekuerzt.
    text, sales_note = split_sales_note(text.rstrip())
    note = f"{sales_note}\n\n{_NOTE_START} (Quelle: {photo.source}), kein Foto des angebotenen Artikels."
    if shorten and platform == ListingPlatform.KLEINANZEIGEN.value:
        text = _make_room(text, note)
    return text + note


def sync_image_note(listing: Listing, item: InventoryItem, *, shorten: bool = True) -> None:
    listing.body = with_image_note(listing.body, item, listing.platform, shorten=shorten)
