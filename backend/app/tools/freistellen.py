"""Eingangsfotos lokal freistellen (Ticket #43, laeuft auf victus, nicht im Image).

Entfernt bei den Fotos eines Import-Verzeichnisses (manifest.json + Fotos, siehe
Skill lego-eingang) den Hintergrund und legt je Foto zwei Kopien daneben:

- `<name>_frei.png`: freigestellt, Hintergrund transparent
- `<name>_weiss.jpg`: freigestellt auf weissem Grund, fuer die Inserate

Die Originale bleiben unveraendert. Es wird nur der Hintergrund ersetzt, nichts
retuschiert: Kartonschaeden bleiben sichtbar (keine Maskennachbearbeitung, kein
Inpainting). Das EAN-Foto bleibt aussen vor: Dateiname mit `ean` als eigenem
Namensteil (`75893_ean.jpg`, `ean-60452.jpg`) oder per `--ohne`.

Mit `--manifest` kommen die weissen Fassungen vorne in die Fotoliste des
Postens (das erste Foto wird Hauptbild); die Originale bleiben dahinter.

Modell: rembg mit `birefnet-general` (BiRefNet, MIT; die Gewichte duerfen laut
Projekt-README kommerziell genutzt werden). Vergleich am 23.12.2026 auf 8 echten
Fotos: `isnet-general-use` (Apache-2.0, ~1 s je Foto) behielt einen Versandkarton
unter der Packung als Vordergrund, `birefnet-general-lite` (~8 s) verlor auf einem
neu gespeicherten JPEG eine von drei Packungen; `birefnet-general` (~14 s, ~8 GB RAM
in der Spitze ohne onnxruntime-Arena) lag auf allen richtig. Per `--modell` waehlbar.
NICHT das rembg-Standardmodell `bria-rmbg`: dessen Gewichte stehen unter
CC BY-NC 4.0 (nicht kommerziell).

Datenschutz: rembg rechnet lokal mit onnxruntime; einmalig laedt es die Modelldatei
von den GitHub-Releases des rembg-Projekts nach `~/.rembg`. Die rembg-Backends
`withoutbg` und `atlascloud` schicken Bilder an Fremdserver und sind gesperrt.

Grenze: Bei Fensterkartons (Figur hinter Klarsichtfolie) stellen alle getesteten
Modelle nur die Figur frei und verwerfen den Karton. Das Tool warnt deshalb, wenn
der Vordergrund weniger als ein Fuenftel des Bildes ausmacht; die weissen Fassungen
vor dem Import ansehen.

    uv run --no-project --with "rembg[cpu]==2.0.95" --with pillow \\
        python -m app.tools.freistellen Eingang/import/2026-12-23 --manifest
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps

MODEL = "birefnet-general"
# Positivliste: lokal rechnende Modelle mit freier Lizenz. Nicht dabei: Web-Backends
# (withoutbg, atlascloud: Bilder gingen an Dritte) und bria-rmbg (CC BY-NC).
LOCAL_MODELS = {"birefnet-general", "birefnet-general-lite", "isnet-general-use", "u2net"}
# Unter diesem Vordergrund-Anteil ist vermutlich Verpackung verloren gegangen.
MIN_FOREGROUND_SHARE = 0.2
MAX_DIMENSION = 2000
JPEG_QUALITY = 90
# Wie INVENTORY_PHOTO_MAX_COUNT der App (import_inventory lehnt mehr ab).
MAX_PHOTOS_PER_ITEM = 8
PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
CUT_SUFFIX = "_frei"
WHITE_SUFFIX = "_weiss"
_EAN = re.compile(r"(^|[^a-z0-9])ean([^a-z0-9]|$)", re.IGNORECASE)

# Bild rein, RGBA-Bild mit Alphamaske raus.
Remover = Callable[[Image.Image], Image.Image]


@dataclass
class CutoutResult:
    done: list[str] = field(default_factory=list)
    skipped_ean: list[str] = field(default_factory=list)
    already: list[str] = field(default_factory=list)
    seconds: list[float] = field(default_factory=list)
    # Fotos mit auffaellig kleinem Vordergrund, Name -> Anteil
    suspicious: dict[str, float] = field(default_factory=dict)


def is_ean_photo(name: str) -> bool:
    return bool(_EAN.search(Path(name).stem))


def is_generated(name: str) -> bool:
    stem = Path(name).stem
    return stem.endswith(CUT_SUFFIX) or stem.endswith(WHITE_SUFFIX)


def stored_share(photo: Path) -> float | None:
    """Vordergrund-Anteil einer vorhandenen freigestellten Kopie."""
    cut_path = output_paths(photo)[0]
    if not cut_path.exists():
        return None
    with Image.open(cut_path) as cut:
        return foreground_share(cut.convert("RGBA"))


def output_paths(photo: Path) -> tuple[Path, Path]:
    return (
        photo.with_name(f"{photo.stem}{CUT_SUFFIX}.png"),
        photo.with_name(f"{photo.stem}{WHITE_SUFFIX}.jpg"),
    )


def rembg_remover(model: str = MODEL) -> Remover:
    """rembg erst hier importieren: Tests und das API-Image brauchen es nicht."""
    if model not in LOCAL_MODELS:
        raise ValueError(f"{model} ist nicht freigegeben, erlaubt: {sorted(LOCAL_MODELS)}")
    import onnxruntime
    from rembg import new_session, remove

    # Ohne Speicher-Arena: birefnet-general braucht dann ~8 statt ~14 GB RAM bei
    # gleicher Laufzeit (gemessen 23.12.2026). Prod laeuft auf derselben Maschine.
    options = onnxruntime.SessionOptions()
    options.enable_cpu_mem_arena = False
    session = new_session(model, sess_opts=options)

    def _remove(image: Image.Image) -> Image.Image:
        # Kein alpha_matting, kein post_process_mask: nur die Maske des Modells,
        # damit Knicke und Druckstellen am Karton erhalten bleiben.
        return remove(image, session=session).convert("RGBA")

    return _remove


def on_white(cutout: Image.Image) -> Image.Image:
    white = Image.new("RGB", cutout.size, (255, 255, 255))
    white.paste(cutout, mask=cutout.getchannel("A"))
    return white


def foreground_share(cutout: Image.Image) -> float:
    histogram = cutout.getchannel("A").histogram()
    return sum(histogram[128:]) / (cutout.width * cutout.height)


def cut_out(photo: Path, remover: Remover, *, overwrite: bool = False) -> float | None:
    """Ein Foto freistellen, gibt den Vordergrund-Anteil zurueck.

    None, wenn beide Kopien schon existieren."""
    cut_path, white_path = output_paths(photo)
    if not overwrite and cut_path.exists() and white_path.exists():
        return None
    with Image.open(photo) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    image.thumbnail((MAX_DIMENSION, MAX_DIMENSION))
    cutout = remover(image)
    if cutout.size != image.size:
        raise ValueError(f"{photo.name}: Maske hat {cutout.size}, Bild {image.size}")
    # Ueber Temp-Namen schreiben: ein Abbruch hinterlaesst keine halbe Kopie,
    # die der naechste Lauf fuer fertig haelt.
    for target, img, fmt, kwargs in (
        (cut_path, cutout, "PNG", {}),
        (white_path, on_white(cutout), "JPEG", {"quality": JPEG_QUALITY}),
    ):
        tmp = target.with_name(f".{target.name}.tmp")
        img.save(tmp, fmt, **kwargs)
        tmp.replace(target)
    return foreground_share(cutout)


def candidates(directory: Path, names: list[str] | None, skip: set[str]) -> tuple[list[Path], list[str]]:
    """(freizustellen, uebersprungene EAN-Fotos). `names` begrenzt auf diese Dateien."""
    if names is None:
        names = sorted(p.name for p in directory.iterdir() if p.suffix.lower() in PHOTO_SUFFIXES)
    todo, ean = [], []
    for name in names:
        if is_generated(name):
            continue
        if name in skip or is_ean_photo(name):
            ean.append(name)
            continue
        todo.append(directory / name)
    return todo, ean


def run(
    directory: Path,
    remover: Remover,
    *,
    names: list[str] | None = None,
    skip: set[str] | None = None,
    overwrite: bool = False,
) -> CutoutResult:
    todo, ean = candidates(directory, names, skip or set())
    result = CutoutResult(skipped_ean=ean)
    for photo in todo:
        if not photo.exists():
            raise FileNotFoundError(photo)
        started = time.perf_counter()
        share = cut_out(photo, remover, overwrite=overwrite)
        if share is None:
            result.already.append(photo.name)
            share = stored_share(photo)
            if share is not None and share < MIN_FOREGROUND_SHARE:
                result.suspicious[photo.name] = share
            continue
        result.seconds.append(time.perf_counter() - started)
        result.done.append(photo.name)
        if share < MIN_FOREGROUND_SHARE:
            result.suspicious[photo.name] = share
    return result


def manifest_photo_names(manifest: dict, *, all_items: bool) -> list[str]:
    names: list[str] = []
    for item in manifest.get("items", []):
        if all_items or item.get("item_type") == "LEGO":
            names.extend(n for n in item.get("photos", []) if n not in names)
    return names


def add_to_manifest(manifest: dict, directory: Path, *, all_items: bool, skip: set[str]) -> list[str]:
    """Weisse Fassungen vorne in die Fotoliste haengen. Gibt Warnungen zurueck."""
    warnings: list[str] = []
    for item in manifest.get("items", []):
        if not (all_items or item.get("item_type") == "LEGO"):
            continue
        photos = [n for n in item.get("photos", []) if not is_generated(n)]
        whites = []
        for name in photos:
            if name in skip or is_ean_photo(name):
                continue
            white = output_paths(directory / name)[1]
            share = stored_share(directory / name)
            # Auffaellige (Fensterkarton?) nicht automatisch zum Hauptbild machen.
            if white.exists() and share is not None and share >= MIN_FOREGROUND_SHARE:
                whites.append(white.name)
        combined = whites + photos
        if len(combined) > MAX_PHOTOS_PER_ITEM:
            warnings.append(
                f"{item.get('key')}: {len(combined)} Fotos waeren mehr als {MAX_PHOTOS_PER_ITEM}, "
                "Fotoliste unveraendert gelassen"
            )
            continue
        item["photos"] = combined
    return warnings


def main() -> None:
    parser = argparse.ArgumentParser(description="Eingangsfotos lokal freistellen (rembg)")
    parser.add_argument("directory", type=Path, help="Import-Verzeichnis mit Fotos (und manifest.json)")
    parser.add_argument("--manifest", action="store_true", help="weisse Fassungen in manifest.json eintragen")
    parser.add_argument("--alle", action="store_true", help="auch Nicht-Lego-Posten des Manifests")
    parser.add_argument("--ohne", action="append", default=[], help="Dateiname nicht freistellen (EAN-Foto)")
    parser.add_argument("--neu", action="store_true", help="vorhandene Kopien ueberschreiben")
    parser.add_argument("--modell", default=MODEL)
    args = parser.parse_args()

    manifest_path = args.directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    names = manifest_photo_names(manifest, all_items=args.alle) if manifest else None
    skip = set(args.ohne)

    started = time.perf_counter()
    remover = rembg_remover(args.modell)
    loaded = time.perf_counter() - started
    result = run(args.directory, remover, names=names, skip=skip, overwrite=args.neu)

    print(f"Modell {args.modell} geladen in {loaded:.1f} s")
    print(f"Freigestellt: {len(result.done)}, schon vorhanden: {len(result.already)}")
    print(f"EAN ausgelassen: {result.skipped_ean}")
    if result.seconds:
        per = sum(result.seconds) / len(result.seconds)
        print(f"Laufzeit: {sum(result.seconds):.1f} s gesamt, {per:.1f} s je Foto")
    for name, share in result.suspicious.items():
        print(f"Pruefen: {name} hat nur {share:.0%} Vordergrund (Fensterkarton?), nicht ins Manifest uebernommen")

    if args.manifest:
        if manifest is None:
            parser.error("--manifest: keine manifest.json im Verzeichnis")
        for warning in add_to_manifest(manifest, args.directory, all_items=args.alle, skip=skip):
            print(f"Warnung: {warning}")
        tmp = manifest_path.with_name(".manifest.json.tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(manifest_path)
        print("manifest.json: weisse Fassungen vorne eingetragen")


if __name__ == "__main__":
    main()
