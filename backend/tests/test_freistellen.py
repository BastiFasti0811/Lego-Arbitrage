"""Freistellen der Eingangsfotos (Ticket #43).

Die Standardtests laufen mit einer Ersatzmaske, damit die CI kein 928-MB-Modell
laedt. `test_real_model_on_real_photo` rechnet mit dem echten Modell auf einem
echten Eingangsfoto (60452, verkleinert, ohne EXIF) und laeuft nur, wenn rembg
installiert ist und FREISTELLEN_MODELLTEST=1 gesetzt ist:

    FREISTELLEN_MODELLTEST=1 uv run --no-project --with "rembg[cpu]==2.0.95" \\
        --with pillow --with pytest python -m pytest tests/test_freistellen.py
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest
from PIL import Image

from app.tools import freistellen

REAL_PHOTO = Path(__file__).parent / "fixtures" / "freistellen" / "60452_vorn.jpg"


def center_mask(image: Image.Image) -> Image.Image:
    """Ersatz fuer das Modell: Mitte (halbe Breite/Hoehe, also ein Viertel) ist Vordergrund."""
    width, height = image.size
    alpha = Image.new("L", image.size, 0)
    alpha.paste(255, (width // 4, height // 4, 3 * width // 4, 3 * height // 4))
    rgba = image.convert("RGBA")
    rgba.putalpha(alpha)
    return rgba


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def import_dir(tmp_path: Path) -> Path:
    shutil.copy(REAL_PHOTO, tmp_path / "60452_vorn.jpg")
    shutil.copy(REAL_PHOTO, tmp_path / "60452_hinten.jpg")
    Image.new("RGB", (200, 120), (240, 240, 240)).save(tmp_path / "60452_ean.jpg")
    return tmp_path


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("60452_ean.jpg", True),
        ("EAN-60452.JPG", True),
        ("ean.jpg", True),
        ("60452_vorn.jpg", False),
        ("PXL_20260922_081958878.jpg", False),
        ("ocean_liner.jpg", False),  # "ean" nur als eigener Namensteil
        ("beans.jpg", False),
    ],
)
def test_ean_photo_is_recognised_by_name(name, expected):
    assert freistellen.is_ean_photo(name) is expected


def test_cut_out_writes_transparent_png_and_white_jpeg_next_to_original(import_dir: Path):
    original = import_dir / "60452_vorn.jpg"
    before = _digest(original)

    result = freistellen.run(import_dir, center_mask)

    assert sorted(result.done) == ["60452_hinten.jpg", "60452_vorn.jpg"]
    assert result.skipped_ean == ["60452_ean.jpg"]
    assert _digest(original) == before, "Original darf sich nicht aendern"

    cut = Image.open(import_dir / "60452_vorn_frei.png")
    white = Image.open(import_dir / "60452_vorn_weiss.jpg")
    source = Image.open(original)
    assert cut.mode == "RGBA" and cut.size == source.size
    assert white.size == (1600, 1600)
    assert cut.getpixel((2, 2))[3] == 0
    assert cut.getpixel((source.width // 2, source.height // 2))[3] == 255
    corner = white.getpixel((2, 2))
    assert all(channel >= 250 for channel in corner)
    # Vordergrund unveraendert uebernommen (nur JPEG-Rauschen), nichts retuschiert.
    cx, cy = source.width // 2, source.height // 2
    assert all(abs(a - b) <= 12 for a, b in zip(white.getpixel((800, 800)), source.getpixel((cx, cy)), strict=True))
    assert not (import_dir / "60452_ean_frei.png").exists()
    assert not list(import_dir.glob(".*.tmp"))
    assert result.suspicious == {}  # Ersatzmaske: ein Viertel ist Vordergrund


def test_small_foreground_is_flagged(import_dir: Path):
    def tiny(image):
        rgba = image.convert("RGBA")
        alpha = Image.new("L", image.size, 0)
        alpha.paste(255, (0, 0, image.width // 4, image.height // 4))
        rgba.putalpha(alpha)
        return rgba

    result = freistellen.run(import_dir, tiny, names=["60452_vorn.jpg"])
    assert set(result.suspicious) == {"60452_vorn.jpg"}
    assert result.suspicious["60452_vorn.jpg"] == pytest.approx(1 / 16, abs=0.01)

    # Zweiter Lauf: Kopie existiert schon, Warnung bleibt trotzdem.
    again = freistellen.run(import_dir, tiny, names=["60452_vorn.jpg"])
    assert again.already == ["60452_vorn.jpg"] and set(again.suspicious) == {"60452_vorn.jpg"}

    # Auffaellige Fassung kommt nicht ins Manifest.
    manifest = {"items": [{"key": "E01", "item_type": "LEGO", "photos": ["60452_vorn.jpg"]}]}
    freistellen.add_to_manifest(manifest, import_dir, all_items=False, skip=set())
    assert manifest["items"][0]["photos"] == ["60452_vorn.jpg"]


def test_second_run_skips_existing_copies(import_dir: Path):
    freistellen.run(import_dir, center_mask)
    calls = []

    def counting(image):
        calls.append(1)
        return center_mask(image)

    again = freistellen.run(import_dir, counting)
    assert again.done == [] and sorted(again.already) == ["60452_hinten.jpg", "60452_vorn.jpg"]
    assert calls == []
    assert not (import_dir / "60452_vorn_frei_frei.png").exists()


def test_explicit_skip_list(import_dir: Path):
    result = freistellen.run(import_dir, center_mask, skip={"60452_hinten.jpg"})
    assert result.done == ["60452_vorn.jpg"]
    assert set(result.skipped_ean) == {"60452_hinten.jpg", "60452_ean.jpg"}


def test_mask_with_wrong_size_is_rejected(import_dir: Path):
    def broken(image):
        return center_mask(image.resize((10, 10)))

    with pytest.raises(ValueError):
        freistellen.run(import_dir, broken, names=["60452_vorn.jpg"])
    assert not (import_dir / "60452_vorn_frei.png").exists()


def test_same_stem_different_suffix_gets_unique_names(tmp_path: Path):
    # Ticket #55: a.jpg und a.png ergaben beide a_frei.png / a_weiss.jpg.
    shutil.copy(REAL_PHOTO, tmp_path / "a.jpg")
    Image.open(REAL_PHOTO).save(tmp_path / "a.png")
    shutil.copy(REAL_PHOTO, tmp_path / "b.jpg")
    originals = {p.name: _digest(p) for p in tmp_path.iterdir()}

    result = freistellen.run(tmp_path, center_mask)

    assert sorted(result.done) == ["a.jpg", "a.png", "b.jpg"]
    produced = sorted(p.name for p in tmp_path.iterdir() if p.name not in originals)
    assert produced == [
        "a_jpg_frei.png",
        "a_jpg_weiss.jpg",
        "a_png_frei.png",
        "a_png_weiss.jpg",
        "b_frei.png",  # ohne Namensvetter bleibt der kurze Name
        "b_weiss.jpg",
    ]
    assert not (tmp_path / "a_frei.png").exists()
    assert {p.name: _digest(p) for p in tmp_path.iterdir() if p.name in originals} == originals

    # Zweiter Lauf erkennt beide als fertig, statt eines zu wiederholen.
    again = freistellen.run(tmp_path, center_mask)
    assert again.done == [] and sorted(again.already) == ["a.jpg", "a.png", "b.jpg"]

    # Manifest bekommt je Foto seine eigene weisse Fassung.
    manifest = {"items": [{"key": "E01", "item_type": "LEGO", "photos": ["a.jpg", "a.png"]}]}
    freistellen.add_to_manifest(manifest, tmp_path, all_items=False, skip=set())
    assert manifest["items"][0]["photos"] == ["a_jpg_weiss.jpg", "a_png_weiss.jpg", "a.jpg", "a.png"]


def test_stem_ending_in_suffix_does_not_clash_with_namesakes(tmp_path: Path):
    # a.jpg (neben a.png) -> a_jpg_frei.png; a_jpg.png darf nicht denselben Namen bekommen.
    shutil.copy(REAL_PHOTO, tmp_path / "a.jpg")
    for name in ("a.png", "a_jpg.png"):
        Image.open(REAL_PHOTO).save(tmp_path / name)

    result = freistellen.run(tmp_path, center_mask)

    assert sorted(result.done) == ["a.jpg", "a.png", "a_jpg.png"]
    assert sorted(p.name for p in tmp_path.glob("*_frei.png")) == [
        "a_jpg_frei.png",
        "a_jpg_png_frei.png",
        "a_png_frei.png",
    ]


@pytest.mark.parametrize("deleted", [["a.png"], ["a.jpg"], ["a.jpg", "a.png"]])
@pytest.mark.parametrize("late", ["a_jpg.png", "a_png.jpg", "a_JPG.png"])
def test_old_copy_of_deleted_namesake_does_not_count_as_done(tmp_path: Path, deleted: list[str], late: str):
    # Ticket #58: a_jpg_frei.png stammt von a.jpg, nicht vom spaeter dazugelegten a_jpg.png.
    shutil.copy(REAL_PHOTO, tmp_path / "a.jpg")
    Image.open(REAL_PHOTO).save(tmp_path / "a.png")
    if late == "a_JPG.png":
        (tmp_path / "a.jpg").rename(tmp_path / "a.JPG")
        deleted = [name.replace(".jpg", ".JPG") for name in deleted]
    freistellen.run(tmp_path, center_mask)
    for name in deleted:
        (tmp_path / name).unlink()
    Image.new("RGB", (300, 200), (200, 30, 30)).save(tmp_path / late)
    before = {p.name: _digest(p) for p in tmp_path.iterdir()}

    result = freistellen.run(tmp_path, center_mask, names=[late])

    assert result.done == [late] and result.already == []
    cut_path, white_path = freistellen.output_paths(tmp_path / late)
    assert cut_path.name not in before and white_path.name not in before
    assert Image.open(cut_path).size == (300, 200)
    # Originale und alte Kopien bleiben, wie sie waren.
    assert {name: _digest(tmp_path / name) for name in before} == before

    # Das Manifest bekommt die eigene weisse Fassung, nicht die alte des Namensvetters.
    manifest = {"items": [{"key": "E01", "item_type": "LEGO", "photos": [late]}]}
    freistellen.add_to_manifest(manifest, tmp_path, all_items=False, skip=set())
    assert manifest["items"][0]["photos"] == [white_path.name, late]
    assert freistellen.run(tmp_path, center_mask, names=[late]).already == [late]


def test_remaining_output_clash_aborts_before_writing(monkeypatch, tmp_path: Path):
    # Sicherheitsnetz: Die Namensregel ist eindeutig, deshalb hier kuenstlich gleiche Ausgabenamen.
    for name in ("a.jpg", "b.jpg"):
        shutil.copy(REAL_PHOTO, tmp_path / name)
    monkeypatch.setattr(
        freistellen, "output_paths", lambda photo: (photo.with_name("x_frei.png"), photo.with_name("x_weiss.jpg"))
    )
    before = sorted(p.name for p in tmp_path.iterdir())

    with pytest.raises(ValueError, match="Gleiche Ausgabenamen"):
        freistellen.run(tmp_path, center_mask)
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_every_local_model_has_a_ram_figure():
    assert set(freistellen.MODEL_RAM_GIB) == freistellen.LOCAL_MODELS


@pytest.mark.parametrize(
    ("available_gib", "ok"),
    [(4.0, False), (9.4, False), (9.5, True), (20.0, True)],
)
def test_memory_check_for_default_model(available_gib, ok):
    problem = freistellen.memory_problem("birefnet-general", int(available_gib * 1024**3))
    if ok:
        assert problem is None
    else:
        assert "Zu wenig freier Arbeitsspeicher" in problem and "birefnet-general" in problem


def test_memory_check_without_meminfo_does_not_block():
    assert freistellen.memory_problem("birefnet-general", None) is None


def test_available_memory_reads_meminfo():
    available = freistellen.available_memory()
    if Path("/proc/meminfo").exists():
        assert available is not None and available > 0
    else:
        assert available is None


def test_main_aborts_before_loading_model_when_ram_is_short(monkeypatch, tmp_path: Path, capsys):
    shutil.copy(REAL_PHOTO, tmp_path / "a.jpg")
    monkeypatch.setattr(freistellen, "available_memory", lambda: 2 * 1024**3)

    def must_not_load(model):
        raise AssertionError("Modell darf nicht geladen werden")

    monkeypatch.setattr(freistellen, "rembg_remover", must_not_load)
    monkeypatch.setattr("sys.argv", ["freistellen", str(tmp_path)])
    with pytest.raises(SystemExit) as exit_info:
        freistellen.main()
    assert exit_info.value.code == 3
    assert "Zu wenig freier Arbeitsspeicher" in capsys.readouterr().err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg"]


@pytest.mark.parametrize("extra", [[], ["--ohne-ram-pruefung"]])
def test_main_rejects_blocked_model_before_ram_check(monkeypatch, tmp_path: Path, capsys, extra: list[str]):
    shutil.copy(REAL_PHOTO, tmp_path / "a.jpg")
    monkeypatch.setattr(freistellen, "available_memory", lambda: 1024**3)
    monkeypatch.setattr("sys.argv", ["freistellen", str(tmp_path), "--modell", "bria-rmbg", *extra])
    with pytest.raises(SystemExit) as exit_info:
        freistellen.main()
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert "bria-rmbg ist nicht freigegeben" in err
    assert "Arbeitsspeicher" not in err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.jpg"]


def test_main_ram_check_can_be_switched_off(monkeypatch, tmp_path: Path):
    shutil.copy(REAL_PHOTO, tmp_path / "a.jpg")
    monkeypatch.setattr(freistellen, "available_memory", lambda: 1024**3)
    monkeypatch.setattr(freistellen, "rembg_remover", lambda model: center_mask)
    monkeypatch.setattr("sys.argv", ["freistellen", str(tmp_path), "--ohne-ram-pruefung"])
    freistellen.main()
    assert (tmp_path / "a_weiss.jpg").exists()


@pytest.mark.parametrize("model", ["withoutbg", "atlascloud", "bria-rmbg", "irgendwas"])
def test_only_allowlisted_models(model):
    with pytest.raises(ValueError, match="nicht freigegeben"):
        freistellen.rembg_remover(model)


def _manifest():
    return {
        "mark": "Eingang 2026-12-23",
        "items": [
            {
                "key": "E01",
                "item_type": "LEGO",
                "set_number": "60452",
                "photos": ["60452_vorn.jpg", "60452_hinten.jpg", "60452_ean.jpg"],
            },
            {"key": "E02", "item_type": "GENERIC", "photos": ["fenster.jpg"]},
        ],
    }


def test_manifest_gets_white_versions_first_and_keeps_originals(import_dir: Path):
    manifest = _manifest()
    names = freistellen.manifest_photo_names(manifest, all_items=False)
    assert names == ["60452_vorn.jpg", "60452_hinten.jpg", "60452_ean.jpg"]
    freistellen.run(import_dir, center_mask, names=names)

    warnings = freistellen.add_to_manifest(manifest, import_dir, all_items=False, skip=set())
    assert warnings == []
    assert manifest["items"][0]["photos"] == [
        "60452_vorn_weiss.jpg",
        "60452_hinten_weiss.jpg",
        "60452_vorn.jpg",
        "60452_hinten.jpg",
        "60452_ean.jpg",
    ]
    assert manifest["items"][1]["photos"] == ["fenster.jpg"]
    # Zweimal eintragen verdoppelt nichts.
    freistellen.add_to_manifest(manifest, import_dir, all_items=False, skip=set())
    assert len(manifest["items"][0]["photos"]) == 5
    json.dumps(manifest)


def test_manifest_respects_the_photo_limit(import_dir: Path):
    names = [f"f{n}.jpg" for n in range(5)]
    for name in names:
        shutil.copy(REAL_PHOTO, import_dir / name)
    manifest = {"items": [{"key": "E01", "item_type": "LEGO", "photos": names}]}
    freistellen.run(import_dir, center_mask, names=names)
    warnings = freistellen.add_to_manifest(manifest, import_dir, all_items=False, skip=set())
    assert warnings and "E01" in warnings[0]
    assert manifest["items"][0]["photos"] == names


@pytest.mark.skipif(
    os.environ.get("FREISTELLEN_MODELLTEST") != "1" or importlib.util.find_spec("rembg") is None,
    reason="echtes Modell nur mit FREISTELLEN_MODELLTEST=1 und installiertem rembg",
)
def test_real_model_on_real_photo(tmp_path: Path):
    photo = tmp_path / "60452_vorn.jpg"
    shutil.copy(REAL_PHOTO, photo)
    result = freistellen.run(tmp_path, freistellen.rembg_remover())
    assert result.done == ["60452_vorn.jpg"]
    alpha = Image.open(tmp_path / "60452_vorn_frei.png").getchannel("A")
    width, height = alpha.size
    # Unten im Bild liegt der braune Umkarton (Hintergrund), die Mitte ist die Lego-Packung.
    background = [alpha.getpixel((x, height - 5)) for x in range(0, width, 20)]
    foreground = [alpha.getpixel((x, height // 2)) for x in range(width // 5, 4 * width // 5, 20)]
    assert sum(v < 30 for v in background) / len(background) > 0.9
    # alle drei Packungen, nicht nur zwei (birefnet-general-lite verlor hier die rechte)
    assert sum(v > 220 for v in foreground) / len(foreground) > 0.85
    assert result.suspicious == {}
