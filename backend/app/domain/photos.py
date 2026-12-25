"""Eigene Fotos und offizielles Set-Bild auseinanderhalten (Ticket #53).

Das offizielle Bild ist ein Zusatzbild. Es zaehlt nirgends als Foto des
Postens: nicht fuer "hat Foto", nicht fuer die KI-Analyse, nicht als Titelbild.
In der Anzeige steht es hinter allen eigenen Fotos.
"""

from enum import StrEnum

from app.domain.condition import normalize_condition


class PhotoKind(StrEnum):
    OWN = "own"
    OFFICIAL = "official"


# eBay-Bilderstandards (https://www.ebay.de/help/policies/listing-policies/x?id=4370,
# gelesen 24.12.2026): keine "Standardbilder bei Artikeln, die gebraucht,
# beschaedigt oder defekt sind". Unbekannter Zustand gilt als gebraucht.
_EBAY_STOCK_IMAGE_CONDITIONS = {"NEW_SEALED", "NEW_OPEN_BOX"}


def is_official(photo) -> bool:
    # `kind` ist an einer neuen Zeile bis zum Flush noch nicht gesetzt.
    return getattr(photo, "kind", None) == PhotoKind.OFFICIAL.value


def _position(photo) -> tuple:
    return (is_official(photo), photo.sort_order or 0, photo.id or 0)


def own_photos(item) -> list:
    return [photo for photo in item.photos if not is_official(photo)]


def official_photo(item):
    return next((photo for photo in item.photos if is_official(photo)), None)


def allows_official_image(condition: str | None, platform: str) -> bool:
    return platform != "EBAY" or normalize_condition(condition) in _EBAY_STOCK_IMAGE_CONDITIONS


def photos_for_listing(item, platform: str) -> list:
    """Bilder in Anzeigen-Reihenfolge: eigene zuerst, das offizielle zuletzt.

    Ohne eigenes Foto bleibt die Liste leer: das offizielle Bild allein saehe
    wie ein Foto des angebotenen Artikels aus."""
    if not own_photos(item):
        return []
    ordered = sorted(item.photos, key=_position)
    if allows_official_image(item.condition, platform):
        return ordered
    return [photo for photo in ordered if not is_official(photo)]
