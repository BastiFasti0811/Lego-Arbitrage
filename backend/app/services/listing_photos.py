"""Fotos eines Postens fuer die Anzeige aufbereiten (Uebergabepaket und eBay)."""

from __future__ import annotations

import shutil
from pathlib import Path

import structlog
from PIL import Image, ImageOps

from app.domain.photos import is_official, photos_for_listing
from app.models.inventory import InventoryItem
from app.models.listing import ListingPlatform

logger = structlog.get_logger()

MAX_PHOTOS = 10
PHOTO_MAX_DIMENSION = 1600
PHOTO_JPEG_QUALITY = 85


def _flatten(img: Image.Image) -> Image.Image:
    """JPEG kennt keine Transparenz: transparente Flaechen weiss statt schwarz."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return img.convert("RGB")


def export_photos(
    item: InventoryItem,
    storage_root: Path,
    target_dir: Path,
    *,
    platform: str = ListingPlatform.KLEINANZEIGEN.value,
) -> list[Path]:
    """Fotos in Anzeigen-Reihenfolge als 01.jpg, 02.jpg ... ablegen.

    Verkleinert und ohne Metadaten: in Handyfotos steckt der Aufnahmeort, und
    der gehoert nicht in eine oeffentliche Anzeige."""
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True)
    written: list[Path] = []
    for photo in photos_for_listing(item, platform):
        if len(written) >= MAX_PHOTOS:
            break
        if is_official(photo) and not written:
            break  # Dateien der eigenen Fotos fehlen: nicht nur das offizielle Bild zeigen
        source = storage_root / str(item.id) / photo.filename
        if not source.exists():
            logger.warning("listing_photos.missing", item_id=item.id, photo=photo.filename)
            continue
        with Image.open(source) as img:
            img = _flatten(ImageOps.exif_transpose(img))
            img.thumbnail((PHOTO_MAX_DIMENSION, PHOTO_MAX_DIMENSION))
            img.info.pop("comment", None)  # Pillow schreibt ihn sonst ins neue JPEG
            target = target_dir / f"{len(written) + 1:02d}.jpg"
            img.save(target, "JPEG", quality=PHOTO_JPEG_QUALITY, optimize=True)
        written.append(target)
    return written
