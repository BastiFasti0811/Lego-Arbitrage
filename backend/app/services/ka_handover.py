"""Uebergabepaket fuer Kleinanzeigen: alles, was ein Mensch zum Einstellen braucht.

ADR 0002 (Entscheidung Sebastian, 22.12.2026): kein Bot fuer Kleinanzeigen. Die
App bereitet Titel, Text, Preis, Kategorie-Hinweis und Fotos vor, ein Mensch
stellt ein und traegt die Anzeigen-URL nach (`.../activate`). Dieses Modul ruft
Kleinanzeigen nicht auf; `CREATE_URL` ist nur ein Link zum Anklicken.

Fehlt etwas (Foto, Zustand) oder passt der Text nicht zum Verkaufsmodus, entsteht
das Paket trotzdem und nennt die Luecke. Ohne Lagerort gibt es kein Paket
(`check_item_can_be_listed`), `missing_parts` nennt ihn fuer die Aufgabenliste.
"""

from __future__ import annotations

import io
import math
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from app.domain.condition import normalize_condition
from app.domain.photos import own_photos, photos_for_listing
from app.models.inventory import InventoryItem, InventoryItemType
from app.models.listing import Listing, ListingPlatform, ListingStatus, PriceType
from app.services.listing_photos import export_photos
from app.services.listing_prepare import ListingPrepareError, check_item_can_be_listed
from app.services.official_image import length_problem, with_image_note
from app.services.sales_mode import SalesMode, text_problem

CREATE_URL = "https://www.kleinanzeigen.de/p-anzeige-aufgeben.html"

# Titelgrenze des Kleinanzeigen-Formulars. Der Text wird nie gekuerzt (#91), `length_problem` meldet ihn.
KA_TITLE_MAX = 65

# Auswahlwerte im Feld "Zustand" auf kleinanzeigen.de (Gegenrichtung zu
# `_LABEL_TO_CONDITION` in app.domain.condition).
_KA_CONDITION = {
    "NEW_SEALED": "Neu",
    "NEW_OPEN_BOX": "Neu",
    "USED_COMPLETE": "Gut",
    "USED_INCOMPLETE": "In Ordnung",
    "UNKNOWN": None,
}
KA_LEGO_CATEGORY = "Familie, Kind & Baby > Spielzeug > LEGO & Duplo"

NO_PHOTOS = "Keine Fotos am Posten hinterlegt"
NO_LOCATION = "Lagerort fehlt"


@dataclass
class Handover:
    listing_id: int
    item_id: int
    title: str
    body: str
    price: int
    price_type: str
    condition: str | None
    category: str | None
    photo_count: int
    create_url: str
    missing: list[str] = field(default_factory=list)


def ka_title(title: str) -> str:
    """Titel auf die 65 Zeichen von Kleinanzeigen kuerzen, an einer Wortgrenze."""
    title = " ".join((title or "").split())
    if len(title) <= KA_TITLE_MAX:
        return title
    cut = title[:KA_TITLE_MAX]
    # Endet der Schnitt genau vor einem Leerzeichen, ist das letzte Wort ganz.
    space = -1 if title[KA_TITLE_MAX] == " " else cut.rfind(" ")
    # Nur an der Wortgrenze kuerzen, wenn dabei nicht der halbe Titel verloren geht.
    if space >= KA_TITLE_MAX // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-–")


def ka_condition(condition: str | None) -> str | None:
    return _KA_CONDITION[normalize_condition(condition)]


def ka_price(price: float) -> int:
    """Kleinanzeigen nimmt nur ganze Euro. Kaufmaennisch gerundet, mindestens 1."""
    return max(1, math.floor(price + 0.5))


def missing_parts(
    listing: Listing, item: InventoryItem, sales_mode: SalesMode = SalesMode.PRIVATE
) -> list[str]:
    """Was vor dem Einstellen noch fehlt. Leer = einstellbereit."""
    missing = []
    if not item.location_box:
        missing.append(NO_LOCATION)
    if not own_photos(item):
        missing.append(NO_PHOTOS)
    if ka_condition(item.condition) is None:
        missing.append("Zustand am Posten nicht eingetragen")
    if not (listing.title or "").strip() or not (listing.body or "").strip():
        missing.append("Titel oder Text fehlt")
    else:
        missing += filter(None, (text_problem(listing.body, sales_mode), length_problem(listing, item)))
    if not listing.current_price or listing.current_price <= 0:
        missing.append("Preis fehlt")
    return missing


def build_handover(
    listing: Listing, item: InventoryItem, sales_mode: SalesMode = SalesMode.PRIVATE
) -> Handover:
    """Formularwerte zum Entwurf. Ohne Titel, Text oder Preis gibt es kein Paket."""
    if listing.platform != ListingPlatform.KLEINANZEIGEN.value:
        raise ListingPrepareError("Ein Übergabepaket gibt es nur für Kleinanzeigen")
    if listing.status != ListingStatus.DRAFT.value:
        raise ListingPrepareError("Ein Übergabepaket gibt es nur für einen Entwurf")
    check_item_can_be_listed(item)
    if not (listing.title or "").strip() or not (listing.body or "").strip():
        raise ListingPrepareError("Der Entwurf hat noch keinen Titel oder Text")
    if not listing.current_price or listing.current_price <= 0:
        raise ListingPrepareError("Der Entwurf hat keinen Preis")
    is_lego = item.item_type == InventoryItemType.LEGO.value
    return Handover(
        listing_id=listing.id,
        item_id=item.id,
        title=ka_title(listing.title),
        body=with_image_note(listing.body, item, listing.platform),
        price=ka_price(listing.current_price),
        price_type="VB" if listing.price_type == PriceType.VB.value else "Festpreis",
        condition=ka_condition(item.condition),
        category=KA_LEGO_CATEGORY if is_lego else (listing.platform_category or None),
        photo_count=len(photos_for_listing(item, listing.platform)),
        create_url=CREATE_URL,
        missing=missing_parts(listing, item, sales_mode),
    )


def handover_text(handover: Handover, missing: list[str]) -> str:
    """Inhalt von `anzeige.txt`."""
    lines = [
        "AUFGABE: Anzeige auf Kleinanzeigen einstellen",
        "",
        f"1. Anzeige aufgeben: {handover.create_url}",
        "2. Werte unten übernehmen, Fotos in Reihenfolge hochladen (01.jpg = Titelbild)",
        "3. Anzeigen-URL in der App am Entwurf eintragen und „Aktiv schalten“",
        "",
    ]
    if missing:
        lines += ["FEHLT NOCH:", *(f"- {entry}" for entry in missing), ""]
    lines += [
        f"Kategorie: {handover.category or 'Vorschlag von Kleinanzeigen prüfen'}",
        f"Zustand: {handover.condition or '—'}",
        f"Preis: {handover.price} € {handover.price_type}",
        "",
        "TITEL",
        handover.title,
        "",
        "BESCHREIBUNG",
        handover.body,
        "",
    ]
    return "\n".join(lines)


def handover_filename(handover: Handover) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", handover.title).strip("-")[:50].strip("-")
    return f"kleinanzeigen-{handover.listing_id}-{slug or 'anzeige'}.zip"


def build_zip(handover: Handover, item: InventoryItem, storage_root: Path) -> bytes:
    """ZIP mit `anzeige.txt` und den aufbereiteten Fotos."""
    with tempfile.TemporaryDirectory(prefix="ka-handover-") as tmp:
        photos = export_photos(item, storage_root, Path(tmp) / "photos")
        missing = list(handover.missing)
        if handover.photo_count and not photos:
            missing.insert(0, "Keine Fotodatei auf dem Server gefunden, Fotos am Posten prüfen")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("anzeige.txt", handover_text(handover, missing))
            for path in photos:
                archive.write(path, path.name)
        return buffer.getvalue()
