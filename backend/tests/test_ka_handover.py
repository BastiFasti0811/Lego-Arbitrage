"""Uebergabepaket fuer Kleinanzeigen: Formularwerte, ZIP, Routen (ADR 0002)."""

import io
import zipfile
from datetime import date

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.routes import ka_handover as routes
from app.api.routes import listings as listing_routes
from app.models import Base
from app.models.inventory import InventoryItem, InventoryItemType, InventoryStatus
from app.models.inventory_photo import InventoryPhoto
from app.models.listing import Listing, ListingStatus
from app.services.ka_handover import (
    KA_TITLE_MAX,
    NO_LOCATION,
    NO_PHOTOS,
    build_handover,
    build_zip,
    ka_condition,
    ka_price,
    ka_title,
    missing_parts,
)
from app.services.listing_photos import MAX_PHOTOS, PHOTO_MAX_DIMENSION, export_photos
from app.services.listing_prepare import ListingPrepareError

KA_URL = "https://www.kleinanzeigen.de/s-anzeige/lego-75192/1234567890-23-1234"


class _AsyncSessionAdapter:
    def __init__(self, sync_session):
        self._session = sync_session

    async def execute(self, statement):
        return self._session.execute(statement)

    async def commit(self):
        self._session.commit()

    async def refresh(self, obj):
        self._session.refresh(obj)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _draft(db, *, photos=("p0.jpg",), item=None, **listing):
    values = {
        "item_type": InventoryItemType.LEGO.value,
        "set_number": "75192",
        "set_name": "Millennium Falcon",
        "buy_price": 100.0,
        "buy_shipping": 0.0,
        "buy_date": date(2026, 1, 10),
        "condition": "NEW_SEALED",
        "quantity": 1,
        "status": InventoryStatus.HOLDING.value,
        "location_box": "B01",
    }
    row = InventoryItem(**{**values, **(item or {})})
    db.add(row)
    db.flush()
    for index, name in enumerate(photos):
        db.add(InventoryPhoto(item_id=row.id, filename=name, sort_order=index))
    entry = Listing(
        **{
            "item_id": row.id,
            "platform": "KLEINANZEIGEN",
            "status": ListingStatus.DRAFT.value,
            "price_type": "VB",
            "title": "LEGO 75192 Millennium Falcon NEU OVP",
            "body": "Neu & versiegelt.\n\nVersand möglich.",
            "current_price": 649.9,
            "check_interval_days": 14,
            "price_drop_percent": 10.0,
            **listing,
        }
    )
    db.add(entry)
    db.flush()
    db.refresh(row)
    return entry, row


def _write_photo(path, size=(3000, 2000), color=(200, 30, 30)):
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    exif[0x010F] = "Pixel 9"  # Hersteller -- steht fuer alle Metadaten
    Image.new("RGB", size, color).save(path, "JPEG", exif=exif)


# ── Formularwerte ────────────────────────────────────────────────────


def test_title_fits_kleinanzeigen_limit_and_cuts_at_word_boundary():
    long_title = "LEGO 75192 Star Wars Millennium Falcon Ultimate Collector Series NEU OVP versiegelt"
    title = ka_title(long_title)
    assert len(title) <= KA_TITLE_MAX
    assert long_title.startswith(title)
    assert long_title[len(title)] == " "
    assert ka_title("  LEGO 10305   Burg  ") == "LEGO 10305 Burg"


def test_title_keeps_last_word_when_it_ends_exactly_at_the_limit():
    title = "x" * 40 + " " + "y" * 24
    assert ka_title(title + " Rest") == title


def test_price_and_condition_use_form_values():
    assert [ka_price(p) for p in (49.5, 49.49, 0.2)] == [50, 49, 1]
    assert ka_condition("NEW_SEALED") == "Neu"
    assert ka_condition("USED_INCOMPLETE") == "In Ordnung"
    assert ka_condition(None) is None


def test_handover_contains_everything_for_the_form(db):
    handover = build_handover(*_draft(db))
    assert (handover.price, handover.price_type, handover.condition) == (650, "VB", "Neu")
    assert handover.category.endswith("LEGO & Duplo")
    assert handover.create_url == "https://www.kleinanzeigen.de/p-anzeige-aufgeben.html"
    assert handover.missing == []


def test_other_items_use_the_category_of_the_draft(db):
    listing, item = _draft(
        db,
        item={"item_type": InventoryItemType.GENERIC.value, "set_number": None},
        platform_category="Elektronik > Audio & Hifi",
        price_type="FIXED",
    )
    handover = build_handover(listing, item)
    assert handover.category == "Elektronik > Audio & Hifi"
    assert handover.price_type == "Festpreis"


@pytest.mark.parametrize(
    ("kwargs", "missing"),
    [
        ({"photos": ()}, NO_PHOTOS),
        ({"item": {"condition": "UNKNOWN"}}, "Zustand am Posten nicht eingetragen"),
        ({"body": "x" * 4001}, "Der Text ist zu lang: 4001 Zeichen, Kleinanzeigen nimmt höchstens 4000 — bitte kürzen"),
    ],
)
def test_gaps_are_named_but_do_not_block_the_package(db, kwargs, missing):
    assert build_handover(*_draft(db, **kwargs)).missing == [missing]


def test_missing_box_is_named_and_blocks_the_package(db):
    listing, item = _draft(db, item={"location_box": None})
    assert missing_parts(listing, item) == [NO_LOCATION] == ["Lagerort fehlt"]
    with pytest.raises(ListingPrepareError, match="Lagerort fehlt"):
        build_handover(listing, item)


# ── ZIP ──────────────────────────────────────────────────────────────


def test_zip_contains_text_and_photos_in_order_without_metadata(db, tmp_path):
    listing, item = _draft(db, photos=("a.jpg", "b.jpg"))
    _write_photo(tmp_path / str(item.id) / "a.jpg", color=(255, 0, 0))
    _write_photo(tmp_path / str(item.id) / "b.jpg", color=(0, 0, 255))

    with zipfile.ZipFile(io.BytesIO(build_zip(build_handover(listing, item), item, tmp_path))) as archive:
        assert archive.namelist() == ["anzeige.txt", "01.jpg", "02.jpg"]
        text = archive.read("anzeige.txt").decode()
        with Image.open(io.BytesIO(archive.read("01.jpg"))) as first:
            assert max(first.size) == PHOTO_MAX_DIMENSION
            assert first.getpixel((10, 10))[0] > 200
            assert len(first.getexif()) == 0
    assert "Preis: 650 € VB" in text
    assert listing.title in text and listing.body in text
    assert "FEHLT NOCH" not in text


@pytest.mark.parametrize("photos", [(), ("weg.jpg",)])
def test_zip_without_photo_files_says_so(db, tmp_path, photos):
    listing, item = _draft(db, photos=photos)
    with zipfile.ZipFile(io.BytesIO(build_zip(build_handover(listing, item), item, tmp_path))) as archive:
        assert archive.namelist() == ["anzeige.txt"]
        assert "FEHLT NOCH" in archive.read("anzeige.txt").decode()


def test_export_stops_at_upload_limit_and_skips_missing_files(db, tmp_path):
    names = tuple(f"{index}.jpg" for index in range(MAX_PHOTOS + 3))
    _, item = _draft(db, photos=names)
    for name in names[1:]:  # das erste Foto fehlt auf der Platte
        _write_photo(tmp_path / str(item.id) / name, size=(400, 300))
    assert len(export_photos(item, tmp_path, tmp_path / "out")) == MAX_PHOTOS


def test_export_drops_jpeg_comment(db, tmp_path):
    _, item = _draft(db, photos=("k.jpg",))
    source = tmp_path / str(item.id) / "k.jpg"
    source.parent.mkdir(parents=True)
    Image.new("RGB", (100, 100)).save(source, "JPEG", comment=b"GEHEIM")
    with Image.open(source) as original:
        assert original.info["comment"] == b"GEHEIM"
    [path] = export_photos(item, tmp_path, tmp_path / "out")
    with Image.open(path) as img:
        assert "comment" not in img.info
    assert b"GEHEIM" not in path.read_bytes()


def test_transparent_png_gets_white_background(db, tmp_path):
    _, item = _draft(db, photos=("t.png",))
    source = tmp_path / str(item.id) / "t.png"
    source.parent.mkdir(parents=True)
    Image.new("RGBA", (100, 100), (0, 0, 0, 0)).save(source)
    [path] = export_photos(item, tmp_path, tmp_path / "out")
    with Image.open(path) as img:
        assert min(img.getpixel((50, 50))) > 240


# ── Routen ───────────────────────────────────────────────────────────


async def test_routes_deliver_package_and_url_closes_the_task(db, tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "PHOTO_STORAGE_ROOT", tmp_path)
    listing, item = _draft(db)
    _write_photo(tmp_path / str(item.id) / "p0.jpg", size=(400, 300))
    session = _AsyncSessionAdapter(db)

    assert (await routes.get_handover(item.id, listing.id, session=session)).photo_count == 1
    response = await routes.download_handover(item.id, listing.id, session=session)
    assert response.media_type == "application/zip"
    expected = f'filename="kleinanzeigen-{listing.id}-LEGO-75192-Millennium-Falcon-NEU-OVP.zip"'
    assert expected in response.headers["content-disposition"]

    data = listing_routes.ListingActivateRequest(url=KA_URL)
    assert (await listing_routes.activate_listing(item.id, listing.id, data, session=session)).status == "ACTIVE"
    assert listing.min_price == 120.99  # 100 € + 10 % Marge + 10,99 € Versand (75192: Paketmasse bekannt)
    with pytest.raises(HTTPException) as exc:
        await routes.get_handover(item.id, listing.id, session=session)
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "kwargs",
    [{"platform": "EBAY"}, {"current_price": None}, {"title": " "}, {"item": {"status": InventoryStatus.SOLD.value}}],
)
async def test_route_rejects_drafts_without_a_package(db, kwargs):
    listing, item = _draft(db, **kwargs)
    with pytest.raises(HTTPException) as exc:
        await routes.get_handover(item.id, listing.id, session=_AsyncSessionAdapter(db))
    assert exc.value.status_code == 400


async def test_unknown_listing_is_404_and_broken_photo_422(db, tmp_path, monkeypatch):
    monkeypatch.setattr(routes, "PHOTO_STORAGE_ROOT", tmp_path)
    listing, item = _draft(db)
    session = _AsyncSessionAdapter(db)
    with pytest.raises(HTTPException) as exc:
        await routes.get_handover(item.id, 999, session=session)
    assert exc.value.status_code == 404

    broken = tmp_path / str(item.id) / "p0.jpg"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"kein Bild")
    with pytest.raises(HTTPException) as exc:
        await routes.download_handover(item.id, listing.id, session=session)
    assert exc.value.status_code == 422
