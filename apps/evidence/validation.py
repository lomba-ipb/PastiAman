"""Server-side validation for uploaded evidence photos and guided capture slots."""

from dataclasses import dataclass
import hashlib
from io import BytesIO
import warnings

from PIL import Image, UnidentifiedImageError

from apps.evidence.angles import DEFAULT_CATEGORY, required_angles_for

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 20_000_000
ALLOWED_IMAGE_FORMATS = ("JPEG", "PNG")
FORMAT_CONTENT_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png"}

PHOTO_KIND_GUIDED = "GUIDED"
PHOTO_KIND_CLOSEUP = "CLOSEUP"
VALID_PHOTO_KINDS = (PHOTO_KIND_GUIDED, PHOTO_KIND_CLOSEUP)

_EXIF_ORIENTATION_TAG = 274
_TRANSPOSED_ORIENTATIONS = frozenset({5, 6, 7, 8})


class EvidenceValidationError(ValueError):
    """Raised when an uploaded photo or capture slot fails server-side validation."""

    def __init__(self, message: str, *, code: str = "invalid_evidence"):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class VerifiedPhoto:
    """Verified metadata extracted from an authoritative original image payload."""

    content_type: str
    image_format: str
    size_bytes: int
    width: int
    height: int
    sha256: str


def sha256_digest(data: bytes | bytearray | memoryview) -> str:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("Expected a bytes-like payload.")
    return hashlib.sha256(data).hexdigest()


def validate_photo_slot(
    kind: str,
    angle: str | None = None,
    *,
    category: str = DEFAULT_CATEGORY,
) -> tuple[str, str | None]:
    """Validate and normalize a (kind, angle) capture slot for the given category."""
    if not isinstance(kind, str) or kind not in VALID_PHOTO_KINDS:
        raise EvidenceValidationError("Jenis foto tidak valid.", code="invalid_kind")
    try:
        allowed_angles = required_angles_for(category)
    except ValueError as exc:
        raise EvidenceValidationError(str(exc), code="invalid_category") from exc

    normalized = None if angle in (None, "") else angle
    if kind == PHOTO_KIND_GUIDED:
        if normalized is None:
            raise EvidenceValidationError("Sudut foto wajib dipilih untuk foto panduan.", code="missing_angle")
        if not isinstance(normalized, str) or normalized not in allowed_angles:
            raise EvidenceValidationError("Sudut foto tidak valid untuk kategori ini.", code="invalid_angle")
        return PHOTO_KIND_GUIDED, normalized
    if normalized is not None:
        raise EvidenceValidationError("Foto detail kerusakan tidak boleh memiliki sudut panduan.", code="unexpected_angle")
    return PHOTO_KIND_CLOSEUP, None


def _oriented_size(image: Image.Image) -> tuple[int, int]:
    width, height = image.size
    try:
        orientation = image.getexif().get(_EXIF_ORIENTATION_TAG)
    except Exception:
        orientation = None
    return (height, width) if orientation in _TRANSPOSED_ORIENTATIONS else (width, height)


def validate_photo_bytes(
    data: bytes | bytearray | memoryview,
    *,
    max_bytes: int = MAX_FILE_BYTES,
    max_pixels: int = MAX_PIXELS,
) -> VerifiedPhoto:
    """Verify still JPEG/PNG bytes via Pillow without trusting client headers.

    Low-resolution photos (< 480px) are accepted here so inspection can guide retakes.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("Expected a bytes-like payload.")

    size_bytes = len(data)
    if size_bytes == 0:
        raise EvidenceValidationError("File foto kosong. Unggah foto JPEG atau PNG.", code="empty_file")
    if size_bytes > max_bytes:
        raise EvidenceValidationError("Ukuran foto melebihi batas maksimal 10 MB.", code="file_too_large")

    raw = bytes(data)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw), formats=ALLOWED_IMAGE_FORMATS) as header:
                image_format = header.format
                if image_format not in FORMAT_CONTENT_TYPES:
                    raise UnidentifiedImageError("Unsupported format")
                if header.width <= 0 or header.height <= 0:
                    raise ValueError("Invalid dimensions")
                if header.width * header.height > max_pixels:
                    raise Image.DecompressionBombError("Photo exceeds pixel limit")
                if getattr(header, "is_animated", False) or getattr(header, "n_frames", 1) > 1:
                    raise EvidenceValidationError(
                        "Foto animasi tidak didukung. Unggah foto diam JPEG atau PNG.",
                        code="animated_image",
                    )
                header.verify()

            with Image.open(BytesIO(raw), formats=ALLOWED_IMAGE_FORMATS) as image:
                image.load()
                width, height = _oriented_size(image)
    except EvidenceValidationError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise EvidenceValidationError(
            "Resolusi foto terlalu besar. Batas maksimal 20 megapiksel.",
            code="too_many_pixels",
        ) from exc
    except UnidentifiedImageError as exc:
        raise EvidenceValidationError(
            "Format foto tidak didukung atau tidak dapat dibaca. Gunakan foto JPEG atau PNG.",
            code="unsupported_format",
        ) from exc
    except (OSError, SyntaxError, ValueError, EOFError) as exc:
        raise EvidenceValidationError(
            "Foto rusak atau tidak lengkap. Ambil ulang foto lalu unggah kembali.",
            code="corrupt_image",
        ) from exc

    return VerifiedPhoto(
        content_type=FORMAT_CONTENT_TYPES[image_format],
        image_format=image_format,
        size_bytes=size_bytes,
        width=width,
        height=height,
        sha256=sha256_digest(raw),
    )
