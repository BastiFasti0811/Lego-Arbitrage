"""Offizielles Set-Bild als Zusatzbild (#53): speichern, einsortieren,
kennzeichnen. Ueber eine echte AsyncSession, damit Nachladefehler auffallen."""

import base64
import io
import zipfile
from datetime import date

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.routes import catalog as catalog_routes
from app.api.routes import inventory as inventory_routes
from app.imaging import square_on_white
from app.models import Base, get_session
from app.models.inventory import InventoryItem, InventoryStatus
from app.models.inventory_photo import InventoryPhoto
from app.models.listing import Listing, ListingStatus
from app.services import ebay_listing
from app.services.catalog import CatalogImage, CatalogRateLimitedError, MockCatalog
from app.services.ebay_api import EbayInputError
from app.services.ka_handover import NO_PHOTOS, build_handover, build_zip
from app.services.listing_photos import export_photos
from app.services.listing_rules import KA_BODY_MAX
from app.services.official_image import length_problem, split_image_note, with_image_note
from app.services.sales_cockpit import has_photo
from app.services.sales_mode import COMMERCIAL_NOTE, SalesMode

NOTE = (
    "Hinweis: Das letzte Bild ist ein offizielles Produktbild (Quelle: Rebrickable), "
    "kein Foto des angebotenen Artikels."
)
BLUE = (0, 0, 255)


def _jpeg(size=(288, 216), color=BLUE) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


class LiveCatalog(MockCatalog):
    """Kennt die drei Fixture-Sets und liefert Bilder wie der echte Katalog."""

    is_mock = False

    def __init__(self):
        self.content = _jpeg()
        self.error: Exception | None = None

    async def download_image(self, image: CatalogImage) -> bytes:
        if self.error:
            raise self.error
        return self.content


@pytest.fixture
async def sessions():
    # Im Speicher: create_all auf eine Datei kostet mehrere Sekunden je Test.
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root = tmp_path / "inventory_photos"
    monkeypatch.setattr(inventory_routes, "PHOTO_STORAGE_ROOT", root)
    return root


@pytest.fixture
def catalog(monkeypatch):
    live = LiveCatalog()
    monkeypatch.setattr(inventory_routes, "get_catalog", lambda: live)
    return live


@pytest.fixture
async def client(sessions, storage):
    async def _session():
        async with sessions() as session:
            yield session

    app = FastAPI()
    app.include_router(inventory_routes.router, prefix="/inventory")
    app.include_router(catalog_routes.router, prefix="/catalog")
    app.dependency_overrides[get_session] = _session
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def _item(sessions, storage, *, own=2, condition="NEW_SEALED", **fields) -> int:
    values = {"item_type": "LEGO", "set_number": "75192", "set_name": "Millennium Falcon",
              "location_box": "B01", **fields}
    photos = [InventoryPhoto(filename=f"own{n}.jpg", content_type="image/jpeg", sort_order=n) for n in range(own)]
    async with sessions() as session:
        item = InventoryItem(
            buy_price=500.0,
            buy_date=date(2026, 1, 10),
            status=InventoryStatus.HOLDING.value,
            condition=condition,
            photos=photos,
            listings=[
                Listing(platform="KLEINANZEIGEN", status=ListingStatus.DRAFT.value, price_type="VB",
                        title="LEGO 75192", body="Toller Falke.", current_price=600.0),
                Listing(platform="EBAY", status=ListingStatus.ACTIVE.value, price_type="FIXED",
                        title="LEGO 75192", body="Läuft schon.", current_price=620.0),
            ],
            **values,
        )
        session.add(item)
        await session.commit()
        folder = storage / str(item.id)
        folder.mkdir(parents=True)
        for n in range(own):
            (folder / f"own{n}.jpg").write_bytes(_jpeg(color=(255, 0, 0)))
        return item.id


async def _load(sessions, item_id) -> InventoryItem:
    async with sessions() as session:
        return (await session.execute(select(InventoryItem).where(InventoryItem.id == item_id))).scalar_one()


async def _bodies(sessions, item_id) -> dict[str, str]:
    return {x.platform: x.body for x in (await _load(sessions, item_id)).listings}


def _zip(handover, item, storage) -> tuple[list[str], str, list[tuple[int, int]]]:
    with zipfile.ZipFile(io.BytesIO(build_zip(handover, item, storage))) as archive:
        names = archive.namelist()
        sizes = [Image.open(io.BytesIO(archive.read(name))).size for name in names[1:]]
        return names, archive.read("anzeige.txt").decode(), sizes


def _upload():
    data = "data:image/jpeg;base64," + base64.b64encode(_jpeg((10, 10))).decode()
    return {"photos": [{"filename": "neu.jpg", "content_type": "image/jpeg", "data_url": data}]}


# ── Speichern ────────────────────────────────────────────────────────


async def test_official_image_is_stored_last_with_kind_and_source(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage)

    response = await client.post(f"/inventory/{item_id}/photos/official")

    assert response.status_code == 200
    assert [(p["kind"], p["source"]) for p in response.json()] == [
        ("own", None), ("own", None), ("official", "Rebrickable"),
    ]
    photo = (await _load(sessions, item_id)).photos[-1]
    assert photo.source_url == "https://cdn.rebrickable.com/media/sets/75192-1/30881.jpg"
    with Image.open(storage / str(item_id) / photo.filename) as image:
        assert (image.format, image.size) == ("JPEG", (1600, 1600))
        assert min(image.getpixel((800, 20))) > 250  # oben weiss aufgefuellt
        assert image.getpixel((800, 800))[2] > 240


async def test_a_second_fetch_replaces_the_first(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage, own=1)
    await client.post(f"/inventory/{item_id}/photos/official")
    first = (await _load(sessions, item_id)).photos[-1].filename

    response = await client.post(f"/inventory/{item_id}/photos/official")

    assert [p["kind"] for p in response.json()] == ["own", "official"]
    files = {p.name for p in (storage / str(item_id)).iterdir()}
    assert first not in files and len(files) == 2


async def test_the_database_allows_only_one_official_image_per_item(sessions, storage):
    item_id = await _item(sessions, storage)
    async with sessions() as session:
        session.add_all([InventoryPhoto(item_id=item_id, filename=f"{n}.jpg", kind="official") for n in range(2)])
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_own_photos_stay_in_front_whatever_happens(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage, own=2)
    await client.post(f"/inventory/{item_id}/photos/official")

    uploaded = (await client.post(f"/inventory/{item_id}/photos", json=_upload())).json()
    assert [p["kind"] for p in uploaded] == ["own", "own", "own", "official"]

    primary = (await client.post(f"/inventory/{item_id}/photos/{uploaded[2]['id']}/make-primary")).json()
    assert [p["id"] for p in primary] == [uploaded[n]["id"] for n in (2, 0, 1, 3)]

    rejected = await client.post(f"/inventory/{item_id}/photos/{uploaded[3]['id']}/make-primary")
    assert rejected.status_code == 400


async def test_official_image_does_not_use_up_a_photo_slot(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage, own=7)
    await client.post(f"/inventory/{item_id}/photos/official")

    assert (await client.post(f"/inventory/{item_id}/photos", json=_upload())).status_code == 200
    assert (await client.post(f"/inventory/{item_id}/photos", json=_upload())).status_code == 400


async def test_split_keeps_the_marking(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage, own=1, quantity=2)
    await client.post(f"/inventory/{item_id}/photos/official")

    response = await client.post(f"/inventory/{item_id}/split", json={"split_quantity": 1})

    assert [(p["kind"], p["source"]) for p in response.json()["photos"]] == [("own", None), ("official", "Rebrickable")]


# ── Fehlerfaelle ─────────────────────────────────────────────────────


async def test_without_key_nothing_is_stored(sessions, storage, client, monkeypatch):
    monkeypatch.setattr(inventory_routes, "get_catalog", MockCatalog)
    item_id = await _item(sessions, storage)

    response = await client.post(f"/inventory/{item_id}/photos/official")

    assert response.status_code == 409 and "REBRICKABLE_API_KEY" in response.json()["detail"]
    assert len((await _load(sessions, item_id)).photos) == 2


@pytest.mark.parametrize(
    ("fields", "status"),
    [({"item_type": "GENERIC", "set_number": None}, 400), ({"set_number": "10497"}, 404)],
)
async def test_items_without_a_catalog_entry_are_rejected(sessions, storage, client, catalog, fields, status):
    item_id = await _item(sessions, storage, **fields)
    assert (await client.post(f"/inventory/{item_id}/photos/official")).status_code == status


async def test_broken_image_and_rate_limit_leave_the_item_untouched(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage)
    catalog.content = b"kein bild"
    assert (await client.post(f"/inventory/{item_id}/photos/official")).status_code == 502
    catalog.error = CatalogRateLimitedError("zu viele Anfragen")
    assert (await client.post(f"/inventory/{item_id}/photos/official")).status_code == 503

    assert len((await _load(sessions, item_id)).photos) == 2
    assert len(list((storage / str(item_id)).iterdir())) == 2


@pytest.mark.parametrize(("provider", "configured"), [(MockCatalog, False), (LiveCatalog, True)])
async def test_status_tells_the_app_whether_to_offer_the_button(client, monkeypatch, provider, configured):
    monkeypatch.setattr(catalog_routes, "get_catalog", provider)
    assert (await client.get("/catalog/status")).json() == {"configured": configured}


# ── Kennzeichnung und Reihenfolge in der Anzeige ─────────────────────


async def test_draft_text_names_the_official_image_and_forgets_it_after_removal(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage)

    official = (await client.post(f"/inventory/{item_id}/photos/official")).json()[-1]
    await client.post(f"/inventory/{item_id}/photos/official")  # Hinweis kommt nicht doppelt
    assert await _bodies(sessions, item_id) == {
        "KLEINANZEIGEN": f"Toller Falke.\n\n{NOTE}",
        "EBAY": "Läuft schon.",  # laufende Anzeige bleibt, wie sie online steht
    }

    await client.delete(f"/inventory/{item_id}/photos/{official['id']}")
    assert (await _bodies(sessions, item_id))["KLEINANZEIGEN"] == "Toller Falke."


async def test_the_note_follows_own_photos_added_and_removed_after_the_official_image(
    sessions, storage, client, catalog
):
    item_id = await _item(sessions, storage, own=0)
    await client.post(f"/inventory/{item_id}/photos/official")
    # Ohne eigenes Foto geht das offizielle Bild nicht raus, also auch kein Hinweis.
    assert (await _bodies(sessions, item_id))["KLEINANZEIGEN"] == "Toller Falke."

    await client.post(f"/inventory/{item_id}/photos", json=_upload())
    photos = (await client.post(f"/inventory/{item_id}/photos", json=_upload())).json()
    assert await _bodies(sessions, item_id) == {
        "KLEINANZEIGEN": f"Toller Falke.\n\n{NOTE}",
        "EBAY": "Läuft schon.",
    }

    await client.delete(f"/inventory/{item_id}/photos/{photos[0]['id']}")
    assert NOTE in (await _bodies(sessions, item_id))["KLEINANZEIGEN"]  # ein eigenes Foto ist noch da
    await client.delete(f"/inventory/{item_id}/photos/{photos[1]['id']}")
    assert (await _bodies(sessions, item_id))["KLEINANZEIGEN"] == "Toller Falke."


async def test_a_photo_saved_while_the_official_image_loads_still_gets_the_note(
    sessions, storage, client, catalog, monkeypatch
):
    item_id = await _item(sessions, storage, own=0)

    async def download(image):
        assert (await client.post(f"/inventory/{item_id}/photos", json=_upload())).status_code == 200
        return _jpeg()

    monkeypatch.setattr(catalog, "download_image", download)
    response = await client.post(f"/inventory/{item_id}/photos/official")

    assert [p["kind"] for p in response.json()] == ["own", "official"]
    assert (await _bodies(sessions, item_id))["KLEINANZEIGEN"] == f"Toller Falke.\n\n{NOTE}"


async def test_text_and_note_together_must_fit_the_kleinanzeigen_limit(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage)
    await client.post(f"/inventory/{item_id}/photos/official")
    item = await _load(sessions, item_id)
    draft = next(x for x in item.listings if x.platform == "KLEINANZEIGEN")
    room = KA_BODY_MAX - len(f"\n\n{NOTE}")

    draft.body = "x" * room  # der Hinweis fehlt noch und kommt erst bei der Uebergabe dazu
    handover = build_handover(draft, item)
    assert handover.missing == []
    assert handover.body == "x" * room + f"\n\n{NOTE}" and len(handover.body) == KA_BODY_MAX

    draft.body += "x"
    handover = build_handover(draft, item)
    assert "zu lang: 4001 Zeichen" in handover.missing[0]
    assert handover.body == draft.body + f"\n\n{NOTE}"  # gemeldet, nicht gekuerzt
    draft.platform = "EBAY"
    assert length_problem(draft, item) is None


@pytest.mark.parametrize("ending", [COMMERCIAL_NOTE, "Gewerblicher Anbieter\nWIDERRUF-GEPRUEFT\nIMPRESSUM-GEPRUEFT"])
async def test_photo_changes_never_shorten_a_long_text(sessions, storage, client, catalog, ending):
    item_id = await _item(sessions, storage, own=1)
    end = f" SCHLUSSWORT\n\n{ending}"
    text = "Zeile mit Text\n" * 300
    text = text[: KA_BODY_MAX - 20 - len(end)] + end
    async with sessions() as session:
        listing = (await session.execute(select(Listing).where(Listing.platform == "KLEINANZEIGEN"))).scalar_one()
        listing.body = text
        await session.commit()

    official = (await client.post(f"/inventory/{item_id}/photos/official")).json()[-1]
    assert (await _bodies(sessions, item_id))["KLEINANZEIGEN"] == f"{text}\n\n{NOTE}"
    photos = (await client.post(f"/inventory/{item_id}/photos", json=_upload())).json()
    await client.delete(f"/inventory/{item_id}/photos/{photos[0]['id']}")
    item = await _load(sessions, item_id)
    draft = next(x for x in item.listings if x.platform == "KLEINANZEIGEN")
    assert draft.body == f"{text}\n\n{NOTE}"
    handover = build_handover(draft, item, SalesMode.COMMERCIAL)
    assert "zu lang" in handover.missing[-1]
    assert f"{text}\n\n{NOTE}" in _zip(handover, item, storage)[1]

    await client.delete(f"/inventory/{item_id}/photos/{official['id']}")
    assert (await _bodies(sessions, item_id))["KLEINANZEIGEN"] == text


@pytest.mark.parametrize(
    ("condition", "platform", "shown"),
    [
        ("NEW_SEALED", "EBAY", True),
        ("NEW_OPEN_BOX", "EBAY", True),
        # eBay: keine Standardbilder bei gebrauchten Artikeln
        ("USED_COMPLETE", "EBAY", False),
        ("UNKNOWN", "EBAY", False),
        ("USED_COMPLETE", "KLEINANZEIGEN", True),
    ],
)
async def test_image_and_note_go_out_together(sessions, storage, client, catalog, tmp_path, condition, platform, shown):
    item_id = await _item(sessions, storage, condition=condition)
    await client.post(f"/inventory/{item_id}/photos/official")
    item = await _load(sessions, item_id)

    paths = export_photos(item, storage, tmp_path / "export", platform=platform)

    assert len(paths) == (3 if shown else 2)
    with Image.open(paths[0]) as first, Image.open(paths[-1]) as last:
        assert first.getpixel((100, 100))[0] > 200  # eigenes Foto (rot) ist das Titelbild
        assert (last.size == (1600, 1600)) is shown
    assert (NOTE in with_image_note("Text", item, platform)) is shown


async def test_a_changed_condition_updates_the_ebay_draft(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage)
    async with sessions() as session:
        listing = (await session.execute(select(Listing).where(Listing.platform == "EBAY"))).scalar_one()
        listing.status = ListingStatus.DRAFT.value
        await session.commit()
    await client.post(f"/inventory/{item_id}/photos/official")
    assert NOTE in (await _bodies(sessions, item_id))["EBAY"]

    response = await client.patch(f"/inventory/{item_id}", json={"condition": "USED_COMPLETE"})

    assert response.status_code == 200
    bodies = await _bodies(sessions, item_id)
    assert bodies["EBAY"] == "Läuft schon." and NOTE in bodies["KLEINANZEIGEN"]


async def test_official_image_alone_is_no_photo(sessions, storage, client, catalog, tmp_path):
    item_id = await _item(sessions, storage, own=0)
    await client.post(f"/inventory/{item_id}/photos/official")
    item = await _load(sessions, item_id)

    assert has_photo(item) is False
    assert export_photos(item, storage, tmp_path / "export") == []
    draft = next(x for x in item.listings if x.platform == "KLEINANZEIGEN")
    handover = build_handover(draft, item)
    assert (handover.missing, handover.photo_count, handover.body) == ([NO_PHOTOS], 0, "Toller Falke.")
    assert _zip(handover, item, storage)[0] == ["anzeige.txt"]
    draft.platform = "EBAY"
    with pytest.raises(EbayInputError, match="mindestens ein Foto"):
        ebay_listing.check_publishable(draft, item)


async def test_missing_own_files_do_not_leave_the_official_image_alone(sessions, storage, client, catalog, tmp_path):
    item_id = await _item(sessions, storage, own=1)
    await client.post(f"/inventory/{item_id}/photos/official")
    (storage / str(item_id) / "own0.jpg").unlink()

    assert export_photos(await _load(sessions, item_id), storage, tmp_path / "export") == []


async def test_handover_package_carries_image_and_note(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage, condition="USED_COMPLETE")
    official = (await client.post(f"/inventory/{item_id}/photos/official")).json()[-1]
    # Das offizielle Bild steht hinten, auch wenn die Sortierung etwas anderes sagt.
    async with sessions() as session:
        (await session.get(InventoryPhoto, official["id"])).sort_order = -1
        await session.commit()
    item = await _load(sessions, item_id)
    draft = next(x for x in item.listings if x.platform == "KLEINANZEIGEN")
    draft.body = "Toller Falke."  # von Hand geleert: das Paket setzt den Hinweis trotzdem

    handover = build_handover(draft, item)

    assert (handover.photo_count, handover.missing) == (3, [])
    assert handover.body == f"Toller Falke.\n\n{NOTE}"
    names, text, sizes = _zip(handover, item, storage)
    assert names == ["anzeige.txt", "01.jpg", "02.jpg", "03.jpg"]
    assert NOTE in text and "FEHLT NOCH" not in text
    assert [size == (1600, 1600) for size in sizes] == [False, False, True]


async def test_handover_package_without_own_files_has_no_official_image(sessions, storage, client, catalog):
    item_id = await _item(sessions, storage, own=1)
    await client.post(f"/inventory/{item_id}/photos/official")
    (storage / str(item_id) / "own0.jpg").unlink()
    item = await _load(sessions, item_id)
    draft = next(x for x in item.listings if x.platform == "KLEINANZEIGEN")

    names, text, _ = _zip(build_handover(draft, item), item, storage)

    assert names == ["anzeige.txt"] and "Keine Fotodatei auf dem Server" in text


# ── Bildpipeline ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("body", "text", "note"),
    [
        ("Falke. \n\n{n} (Quelle: A).", "Falke.", "{n} (Quelle: A)."),
        ("Falke.\n\n{n} A.\n\nVersand.", "Falke.\n\nVersand.", "{n} A."),
        ("Falke.\n{n} A.\n \n{n} B.\nEnde ", "Falke.\nEnde ", "{n} A."),
        ("  {n} A.", "", "{n} A."),
        ("Falke. \n", "Falke. \n", ""),
    ],
)
def test_split_removes_every_note_with_the_space_before_it(body, text, note):
    start = "Hinweis: Das letzte Bild ist ein offizielles Produktbild"
    assert split_image_note(body.format(n=start)) == (text, note.format(n=start))


@pytest.mark.parametrize("size", [(300, 900), (900, 300), (4000, 4000), (40, 30)])
def test_square_on_white_keeps_the_whole_cutout(size):
    cutout = Image.new("RGBA", size, (0, 0, 0, 0))
    cutout.paste((200, 30, 30, 255), (size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4))

    result = square_on_white(cutout)

    assert (result.mode, result.size) == ("RGB", (1600, 1600))
    assert result.getpixel((0, 0)) == (255, 255, 255)
    assert result.getpixel((800, 800)) == (200, 30, 30)
    # Seitenverhaeltnis bleibt: die Flaeche ist halb so breit und hoch wie das eingepasste Bild.
    red = result.convert("L").point(lambda v: 255 if v < 128 else 0).getbbox()
    scale = 1600 / max(size)
    assert red[2] - red[0] == pytest.approx(size[0] * scale / 2, abs=25)
    assert red[3] - red[1] == pytest.approx(size[1] * scale / 2, abs=25)
