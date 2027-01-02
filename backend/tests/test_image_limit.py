"""Pixelgrenze beim Hochladen und beim Aufbereiten der Fotos."""

import base64
import io
import struct
import zlib
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

from app.ai import prepare_photo
from app.api.routes import inventory as inventory_routes
from app.api.routes import ka_handover as handover_routes
from app.api.routes import listings as listing_routes
from app.models.listing import ListingStatus
from app.services.catalog import CatalogError
from app.services.ebay_api import EbayClient
from app.services.official_image import _to_listing_jpeg
from tests.test_ebay_listing import CONFIG, _draft, db, fake, photo_root  # noqa: F401

TOO_LARGE = [(13370, 13370), (20000, 20000)]
# Volle Aufloesung ueblicher 48- und 50-MP-Handys.
PHONES = [(8064, 6048), (8160, 6120), (8160, 6144), (8192, 6144)]


def _png(size: tuple[int, int]) -> bytes:
    """Einfarbiges PNG, zeilenweise gebaut: Pillow braeuchte dafuer ein Byte je Pixel."""
    width, height = size

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    packer = zlib.compressobj(9)
    row = bytes(1 + (width + 7) // 8)
    pixels = b"".join(packer.compress(row) for _ in range(height)) + packer.flush()
    header = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def _upload(content: bytes):
    data_url = "data:image/png;base64," + base64.b64encode(content).decode()
    return inventory_routes.InventoryPhotoUpload(filename="foto.png", content_type="image/png", data_url=data_url)


@pytest.fixture
def routes(monkeypatch, db, fake, photo_root):  # noqa: F811
    for module in (handover_routes, listing_routes):
        monkeypatch.setattr(module, "PHOTO_STORAGE_ROOT", photo_root)
    monkeypatch.setattr(
        listing_routes,
        "ebay_client",
        lambda confirmed: EbayClient(CONFIG, confirmed=confirmed, transport=httpx.MockTransport(fake.handler)),
    )

    def draft(platform: str, second_photo: bytes):
        listing, item = _draft(db, photo_root, platform=platform)
        (photo_root / str(item.id) / "p1.jpg").write_bytes(second_photo)
        return listing, item

    return SimpleNamespace(db=db, fake=fake, draft=draft)


@pytest.mark.parametrize("size", TOO_LARGE)
def test_upload_rejects_too_many_pixels(size):
    with pytest.raises(HTTPException) as exc:
        inventory_routes._decode_photo_payload(_upload(_png(size)))
    assert exc.value.status_code == 422
    assert exc.value.detail == "Foto foto.png hat zu viele Bildpunkte (max. 52 Megapixel)"


@pytest.mark.parametrize("size", [(800, 800), *PHONES])
def test_upload_accepts_usual_photos(size):
    content = _png(size)
    assert inventory_routes._decode_photo_payload(_upload(content)) == ("image/png", content)


# Zweiter Fall: DDS-Kopf mit unbekanntem Pixelformat, dafuer wirft Pillow NotImplementedError.
@pytest.mark.parametrize("content", [b"kein Bild", b"DDS " + struct.pack("<I", 124) + bytes(120)])
def test_upload_still_accepts_what_pillow_cannot_read(content):
    assert inventory_routes._decode_photo_payload(_upload(content))[1] == content


@pytest.mark.parametrize("size", TOO_LARGE)
async def test_handover_package_names_the_photo_with_too_many_pixels(routes, size):
    listing, item = routes.draft("KLEINANZEIGEN", _png(size))
    with pytest.raises(HTTPException) as exc:
        await handover_routes.download_handover(item.id, listing.id, session=routes.db)
    assert exc.value.status_code == 400
    assert exc.value.detail.startswith("Foto 2 hat zu viele Bildpunkte")


@pytest.mark.parametrize("size", TOO_LARGE)
async def test_ebay_publish_names_the_photo_with_too_many_pixels(routes, size):
    listing, item = routes.draft("EBAY", _png(size))
    with pytest.raises(HTTPException) as exc:
        await listing_routes.publish_on_ebay(item.id, listing.id, confirm_ebay=True, session=routes.db)
    assert exc.value.status_code == 400
    assert exc.value.detail.startswith("Foto 2 hat zu viele Bildpunkte")
    assert listing.status == ListingStatus.DRAFT.value
    assert not [call for call in routes.fake.calls if call.url.path.endswith("create_image_from_file")]


async def test_usual_photos_reach_both_platforms(routes):
    listing, item = routes.draft("KLEINANZEIGEN", _png((800, 800)))
    response = await handover_routes.download_handover(item.id, listing.id, session=routes.db)
    assert response.status_code == 200
    listing, item = routes.draft("EBAY", _png((800, 800)))
    published = await listing_routes.publish_on_ebay(item.id, listing.id, confirm_ebay=True, session=routes.db)
    assert published.status == ListingStatus.ACTIVE.value


@pytest.mark.parametrize("size", TOO_LARGE)
def test_analysis_and_catalog_image_use_the_same_limit(tmp_path, size):
    path = tmp_path / "foto.png"
    path.write_bytes(_png(size))
    with pytest.raises(Image.DecompressionBombError):
        prepare_photo(path, "image/png")
    with pytest.raises(CatalogError):
        _to_listing_jpeg(path.read_bytes())


def test_analysis_and_catalog_image_take_usual_sizes(tmp_path):
    path = tmp_path / "foto.png"
    path.write_bytes(_png((800, 800)))
    assert prepare_photo(path, "image/png") == (path.read_bytes(), "image/png")
    assert Image.open(io.BytesIO(_to_listing_jpeg(path.read_bytes()))).size == (1600, 1600)
