"""Eingangsfotos lokal freistellen (Ticket #43, laeuft auf victus, nicht im Image).

Entfernt bei den Fotos eines Import-Verzeichnisses (manifest.json + Fotos, siehe
Skill lego-eingang) den Hintergrund und legt je Foto zwei Kopien daneben:

- `<name>_frei.png`: freigestellt, Hintergrund transparent
- `<name>_weiss.jpg`: freigestellt auf weissem Grund, 1:1 mit 1600 px, fuer die Inserate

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

Speicher: Vor dem Laden des Modells prueft das Tool den freien Arbeitsspeicher
(MemAvailable aus /proc/meminfo) und bricht mit Meldung ab, wenn er fuer das Modell
plus Reserve nicht reicht (Ticket #55). Auf victus laufen die Prod-Container mit;
ein Lauf, der in den Swap faellt, bremst sie aus. `--ohne-ram-pruefung` schaltet
die Pruefung ab.

Namen: Gibt es im Ordner Fotos mit gleichem Stamm (`a.jpg` und `a.png`), steht die
Endung im Ausgabenamen (`a_jpg_frei.png`, `a_png_frei.png`), damit keine Kopie die
andere ueberschreibt. Dasselbe gilt fuer Fotos, deren Stamm selbst auf eine Endung
endet (`a_jpg.png` -> `a_jpg_png_frei.png`): Sonst hielte das Tool eine alte Kopie von
`a.jpg` fuer die fertige Fassung (Ticket #58). Bleiben trotzdem zwei Fotos mit
demselben Ausgabenamen, bricht der Lauf vor dem ersten Foto ab.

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

from app.imaging import square_on_white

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
# Spitzenbedarf in GiB je Modell (onnxruntime ohne Arena). birefnet-general gemessen
# 23.12.2026 (~8 GB); die anderen sind Schaetzungen nach Modellgroesse, grosszuegig.
MODEL_RAM_GIB = {
    "birefnet-general": 8.0,
    "birefnet-general-lite": 5.0,
    "isnet-general-use": 2.0,
    "u2net": 2.0,
}
# Bleibt fuer Prod-Container und System frei.
RAM_RESERVE_GIB = 1.5
_GIB = 1024**3
# Stamm, der wie ein Ausgabename mit Endung aussieht (a_jpg.png neben a_jpg_frei.png).
_STEM_WITH_SUFFIX = re.compile(r"_(jpg|jpeg|png|webp)$", re.IGNORECASE)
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


def _has_namesake(photo: Path) -> bool:
    """Liegt ein anderes Foto mit gleichem Stamm im Ordner (a.jpg neben a.png)?"""
    try:
        siblings = list(photo.parent.iterdir())
    except FileNotFoundError:
        return False
    return any(p.name != photo.name and p.stem == photo.stem and p.suffix.lower() in PHOTO_SUFFIXES for p in siblings)


def output_paths(photo: Path) -> tuple[Path, Path]:
    base = photo.stem
    if _has_namesake(photo) or _STEM_WITH_SUFFIX.search(photo.stem):
        # a.jpg + a.png ergaeben sonst beide a_frei.png / a_weiss.jpg; a_jpg.png traefe
        # auf a_jpg_frei.png, auch wenn das nur noch die alte Kopie von a.jpg ist.
        base = f"{photo.stem}_{photo.suffix.lstrip('.')}"
    return (
        photo.with_name(f"{base}{CUT_SUFFIX}.png"),
        photo.with_name(f"{base}{WHITE_SUFFIX}.jpg"),
    )


def output_collisions(photos: list[Path]) -> list[str]:
    """Ausgabedateien, die mehr als ein Foto beschreiben wuerde (sollte nie vorkommen)."""
    owners: dict[Path, str] = {}
    clashes: list[str] = []
    for photo in photos:
        for target in output_paths(photo):
            other = owners.setdefault(target, photo.name)
            if other != photo.name:
                clashes.append(f"{target.name} ({other} und {photo.name})")
    return clashes


def available_memory() -> int | None:
    """Verfuegbarer Arbeitsspeicher in Byte (MemAvailable), None ohne /proc/meminfo."""
    try:
        text = Path("/proc/meminfo").read_text(encoding="ascii")
    except OSError:
        return None
    match = re.search(r"^MemAvailable:\s+(\d+) kB", text, re.MULTILINE)
    return int(match.group(1)) * 1024 if match else None


def memory_problem(model: str, available: int | None) -> str | None:
    """Fehlermeldung, wenn der freie Speicher fuer das Modell nicht reicht, sonst None."""
    if available is None:
        return None
    needed = MODEL_RAM_GIB.get(model, max(MODEL_RAM_GIB.values())) + RAM_RESERVE_GIB
    if available >= needed * _GIB:
        return None
    return (
        f"Zu wenig freier Arbeitsspeicher fuer {model}: {available / _GIB:.1f} GiB verfuegbar, "
        f"gebraucht ~{needed:.1f} GiB (Modell plus {RAM_RESERVE_GIB:.1f} GiB Reserve fuer Prod). "
        "Abgebrochen, bevor das Modell geladen wurde. Speicher freimachen, spaeter erneut "
        "starten, ein kleineres --modell waehlen oder bewusst --ohne-ram-pruefung."
    )


def model_problem(model: str) -> str | None:
    """Fehlermeldung, wenn das Modell nicht auf der Positivliste steht, sonst None."""
    if model in LOCAL_MODELS:
        return None
    return f"{model} ist nicht freigegeben, erlaubt: {sorted(LOCAL_MODELS)}"


def rembg_remover(model: str = MODEL) -> Remover:
    """rembg erst hier importieren: Tests und das API-Image brauchen es nicht."""
    blocked = model_problem(model)
    if blocked:
        raise ValueError(blocked)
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
        (white_path, square_on_white(cutout), "JPEG", {"quality": JPEG_QUALITY}),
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
    clashes = output_collisions(todo)
    if clashes:
        raise ValueError("Gleiche Ausgabenamen, nichts freigestellt: " + ", ".join(clashes))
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
    parser.add_argument(
        "--ohne-ram-pruefung", action="store_true", help="nicht vorher pruefen, ob der Arbeitsspeicher reicht"
    )
    args = parser.parse_args()

    # Vor der RAM-Pruefung: sonst raet deren Meldung zu mehr Speicher fuer ein gesperrtes Modell.
    blocked = model_problem(args.modell)
    if blocked:
        parser.error(blocked)

    manifest_path = args.directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    names = manifest_photo_names(manifest, all_items=args.alle) if manifest else None
    skip = set(args.ohne)

    if args.ohne_ram_pruefung:
        print("RAM-Pruefung abgeschaltet (--ohne-ram-pruefung)")
    else:
        available = available_memory()
        if available is None:
            print("Hinweis: freier Arbeitsspeicher nicht lesbar (/proc/meminfo), Pruefung uebersprungen")
        problem = memory_problem(args.modell, available)
        if problem:
            parser.exit(3, f"Fehler: {problem}\n")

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
