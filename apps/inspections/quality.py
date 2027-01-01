import warnings
from io import BytesIO

from PIL import Image, ImageFilter, ImageOps, ImageStat

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 20_000_000
MIN_SHORT_SIDE = 480
PHOTO_FORMATS = ("JPEG", "PNG")
ANALYSIS_SIZE = (640, 640)
MIN_BRIGHTNESS = 45
MAX_BRIGHTNESS = 220
MIN_SHARPNESS = 8


def decode_photo(data: bytes) -> Image.Image:
    """Check dimensions before allocating pixels. Return a detached, oriented image."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(data), formats=PHOTO_FORMATS) as header:
            if header.width * header.height > MAX_PIXELS:
                raise Image.DecompressionBombError("Photo exceeds pixel limit")
            if getattr(header, "is_animated", False):
                raise ValueError("Expected a still photo")
            header.verify()

    # Pillow requires reopening after verify(). Loading also catches truncated JPEGs.
    with Image.open(BytesIO(data), formats=PHOTO_FORMATS) as image:
        return ImageOps.exif_transpose(image)


def measure_photo(image: Image.Image) -> tuple[float, float]:
    """Reduce the detached image in place and measure luminance and edge strength."""
    image.thumbnail(ANALYSIS_SIZE)
    if image.mode == "I;16":
        image = image.point(lambda value: value / 257)
    if image.has_transparency_data:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))

    gray = image.convert("L")
    brightness = ImageStat.Stat(gray).mean[0]
    if min(gray.size) < 3:
        return brightness, 0.0

    # FIND_EDGES leaves the outermost pixels untouched. Exclude that border.
    edges = gray.filter(ImageFilter.FIND_EDGES)
    interior = edges.crop((1, 1, edges.width - 1, edges.height - 1))
    return brightness, ImageStat.Stat(interior).rms[0]
