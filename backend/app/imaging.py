"""Listing-Bild: 1:1, 1600 px, JPEG, weisser Grund (Ticket #53).

Eingabe sind Bilder, deren Hintergrund schon weiss oder transparent ist: das
freigestellte Foto aus `app.tools.freistellen` und das offizielle Set-Bild.
Unbearbeitete Fotos laufen hier nicht durch: weisse Balken um ein Foto mit
Hintergrund wirken wie ein Rahmen, und den verbietet eBay (Bilderstandards).

Nur Pillow: das Freistell-Tool laeuft ohne die Abhaengigkeiten der App.
"""

from PIL import Image, ImageOps

LISTING_IMAGE_SIZE = 1600
WHITE = (255, 255, 255)


def square_on_white(image: Image.Image, size: int = LISTING_IMAGE_SIZE) -> Image.Image:
    """Ganzes Bild mittig auf ein weisses Quadrat. Schneidet nichts ab."""
    fitted = ImageOps.contain(image.convert("RGBA"), (size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), WHITE)
    canvas.paste(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2), mask=fitted.getchannel("A"))
    return canvas
