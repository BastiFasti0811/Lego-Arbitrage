"""Bilder oeffnen (Pixelgrenze) und Listing-Bild: 1:1, 1600 px, JPEG, weisser Grund (#53).

Eingabe des Listing-Bildes sind Bilder, deren Hintergrund schon weiss oder transparent ist: das
freigestellte Foto aus `app.tools.freistellen` und das offizielle Set-Bild.
Unbearbeitete Fotos laufen hier nicht durch: weisse Balken um ein Foto mit
Hintergrund wirken wie ein Rahmen, und den verbietet eBay (Bilderstandards).

Nur Pillow: das Freistell-Tool laeuft ohne die Abhaengigkeiten der App.
"""

from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps

LISTING_IMAGE_SIZE = 1600
WHITE = (255, 255, 255)

# Pillow warnt ab diesem Wert und bricht beim Doppelten ab (DecompressionBombError), also ueber
# 52 Megapixel. 50-MP-Handys liefern bis 8192 x 6144 = 50,3 MP, deshalb nicht 25 Millionen.
Image.MAX_IMAGE_PIXELS = 26_000_000
TOO_MANY_PIXELS = f"hat zu viele Bildpunkte (max. {2 * Image.MAX_IMAGE_PIXELS // 1_000_000} Megapixel)"


def open_image(source: Path | BinaryIO) -> Image.Image:
    """`Image.open` fuer die App: Wer hierueber oeffnet, hat die Pixelgrenze sicher geladen.

    Liest nur den Dateikopf; zu grosse Bilder loesen `Image.DecompressionBombError` aus."""
    return Image.open(source)


def square_on_white(image: Image.Image, size: int = LISTING_IMAGE_SIZE) -> Image.Image:
    """Ganzes Bild mittig auf ein weisses Quadrat. Schneidet nichts ab."""
    fitted = ImageOps.contain(image.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), WHITE)
    canvas.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2), mask=fitted.getchannel("A"))
    return canvas
