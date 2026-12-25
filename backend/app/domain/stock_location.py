"""Interne SKU und Lagerort (Kiste/Fach) eines Inventarpostens.

Ohne SKU und Kiste kein Listing (Entscheidung Sebastian, 22.12.2026). Das Fach
ist optional: ein grosses Set liegt ohne Beutel oder Fach in der Kiste.
"""

import re

BOX_MAX_LENGTH = 20
SLOT_MAX_LENGTH = 50

_BOX = re.compile(r"(?:kiste|box|b)?[\s.\-]*0*(\d{1,3})", re.IGNORECASE)
# Nur wenn der ganze Text aufgeht. "Dachboden Kiste 3" bleibt Freitext: "Keller
# Kiste 3" waere sonst dieselbe B03.
_FREE_TEXT = re.compile(
    r"(?P<box>(?:kiste|box|b)[\s.\-]*\d{1,3})(?:[\s,;/\-]+(?:(?:beutel|fach)\s*)?(?P<slot>[a-z]?\d{1,3}|[a-z]))?",
    re.IGNORECASE,
)


def sku_for(item_id: int) -> str:
    """`L-0042`. Haengt an der ID: Postgres vergibt sie nie zweimal, auch nicht nach dem Loeschen."""
    return f"L-{item_id:04d}"


def location_input(value: object) -> str | None:
    """Rohwert aus JSON als Text: `3` gilt wie `"3"`. Alles andere ist ein ValueError, also 422 statt 500."""
    if value is None or isinstance(value, str):
        return value
    # bool ist in Python auch ein int
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return str(value)
    raise ValueError("Kiste und Fach müssen Text oder eine ganze Zahl ab 0 sein")


def normalize_box(value: str | None) -> str | None:
    """`3`, `b3`, `Kiste 3` -> `B03`; andere Namen nur getrimmt und gross. Leer -> None."""
    text = " ".join((value or "").split())
    if not text:
        return None
    match = _BOX.fullmatch(text)
    return f"B{int(match.group(1)):02d}" if match else text.upper()


def normalize_slot(value: str | None) -> str | None:
    return " ".join((value or "").split()).upper() or None


def parse_free_text(value: str | None) -> tuple[str, str | None] | None:
    """Freitext-Lagerort in Kiste und Fach zerlegen, None wenn das nicht eindeutig geht."""
    match = _FREE_TEXT.fullmatch(" ".join((value or "").split()))
    if match is None:
        return None
    return normalize_box(match.group("box")), normalize_slot(match.group("slot"))


def location_label(item) -> str | None:
    """`B03/2`, `B03` ohne Fach, None ohne Kiste."""
    if not item.location_box:
        return None
    return f"{item.location_box}/{item.location_slot}" if item.location_slot else item.location_box
