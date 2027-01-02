import hashlib
from io import BytesIO
import struct
import zlib

from django.test import SimpleTestCase
from PIL import Image

from apps.evidence.angles import (
    ANGLE_LABELS, CLOSEUP_LABEL, REQUIRED_ANGLES, SHOE_REGIONS,
    angle_choices_for, angle_specs_for, get_angle_label, is_valid_angle, required_angles_for,
)
from apps.evidence.validation import (
    EvidenceValidationError, PHOTO_KIND_CLOSEUP, PHOTO_KIND_GUIDED,
    sha256_digest, validate_photo_bytes, validate_photo_slot,
)


def _make_image(fmt="JPEG", size=(640, 480), color=(40, 90, 160), *, exif=None):
    buf = BytesIO()
    kwargs = {"format": fmt}
    if exif is not None:
        kwargs["exif"] = exif
    Image.new("RGB", size, color).save(buf, **kwargs)
    return buf.getvalue()


def _make_apng(size=(64, 64)):
    buf = BytesIO()
    f1, f2 = Image.new("RGB", size, (255, 0, 0)), Image.new("RGB", size, (0, 255, 0))
    f1.save(buf, format="PNG", save_all=True, append_images=[f2], duration=100)
    return buf.getvalue()


def _make_png_header(width, height):
    """Minimal PNG header declaring huge dimensions without allocating pixels."""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data))
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND"))
    return b"\x89PNG\r\n\x1a\n" + ihdr + iend


class AngleRegistryTests(SimpleTestCase):
    def test_shoes_angles_and_regions_match_inspection_contract(self):
        expected = ("front", "back", "left", "right", "top", "sole")
        self.assertEqual(REQUIRED_ANGLES["shoes"], expected)
        self.assertEqual(required_angles_for("shoes"), expected)
        self.assertEqual(tuple(SHOE_REGIONS.keys()), expected)
        self.assertEqual(tuple(s.code for s in angle_specs_for("shoes")), expected)
        self.assertEqual(angle_choices_for("shoes"), tuple((c, ANGLE_LABELS[c]) for c in expected))

    def test_angle_validation_labels_and_unknown_inputs(self):
        self.assertTrue(is_valid_angle("sole"))
        for bad in ("FRONT", "", None, "bottom"):
            self.assertFalse(is_valid_angle(bad))
        self.assertEqual(get_angle_label("sole"), "Sol sepatu")
        self.assertEqual(get_angle_label(None), CLOSEUP_LABEL)
        with self.assertRaises(ValueError):
            required_angles_for("electronics")
        with self.assertRaises(ValueError):
            angle_specs_for("electronics")
        with self.assertRaises(ValueError):
            get_angle_label("unknown")


class EvidenceValidationTests(SimpleTestCase):
    def assertValidationError(self, expected_code, func, *args, **kwargs):
        with self.assertRaises(EvidenceValidationError) as ctx:
            func(*args, **kwargs)
        self.assertEqual(ctx.exception.code, expected_code)

    def test_guided_and_closeup_slots(self):
        self.assertEqual(validate_photo_slot(PHOTO_KIND_GUIDED, "front"), ("GUIDED", "front"))
        self.assertEqual(validate_photo_slot(PHOTO_KIND_CLOSEUP, None), ("CLOSEUP", None))
        self.assertEqual(validate_photo_slot(PHOTO_KIND_CLOSEUP, ""), ("CLOSEUP", None))

        invalid = [
            (("OTHER", "front"), "invalid_kind"),
            ((PHOTO_KIND_GUIDED, None), "missing_angle"),
            ((PHOTO_KIND_GUIDED, ""), "missing_angle"),
            ((PHOTO_KIND_GUIDED, "FRONT"), "invalid_angle"),
            ((PHOTO_KIND_GUIDED, "bottom"), "invalid_angle"),
            ((PHOTO_KIND_CLOSEUP, "front"), "unexpected_angle"),
        ]
        for (kind, angle), code in invalid:
            with self.subTest(kind=kind, angle=angle):
                self.assertValidationError(code, validate_photo_slot, kind, angle)
        self.assertValidationError("invalid_category", validate_photo_slot, PHOTO_KIND_GUIDED, "front", category="unknown")

    def test_accepts_valid_jpeg_png_low_resolution_and_exif_orientation(self):
        jpeg = _make_image("JPEG", (800, 600))
        v_jpg = validate_photo_bytes(jpeg)
        self.assertEqual((v_jpg.content_type, v_jpg.image_format, v_jpg.width, v_jpg.height), ("image/jpeg", "JPEG", 800, 600))
        self.assertEqual(v_jpg.size_bytes, len(jpeg))
        self.assertEqual(v_jpg.sha256, hashlib.sha256(jpeg).hexdigest())

        png = _make_image("PNG", (120, 90))  # Low-res accepted; inspection surfaces LOW_RESOLUTION
        v_png = validate_photo_bytes(bytearray(png))
        self.assertEqual((v_png.content_type, v_png.image_format, v_png.width, v_png.height), ("image/png", "PNG", 120, 90))
        self.assertEqual(v_png.sha256, sha256_digest(memoryview(png)))

        exif = Image.Exif()
        exif[274] = 6  # Rotate 90 degrees clockwise
        v_rot = validate_photo_bytes(_make_image("JPEG", (400, 200), exif=exif.tobytes()))
        self.assertEqual((v_rot.width, v_rot.height), (200, 400))

    def test_rejects_empty_oversize_and_non_bytes(self):
        with self.assertRaises(TypeError):
            validate_photo_bytes("not-bytes")
        with self.assertRaises(TypeError):
            sha256_digest("not-bytes")
        self.assertValidationError("empty_file", validate_photo_bytes, b"")
        jpeg = _make_image("JPEG", (64, 64))
        self.assertValidationError("file_too_large", validate_photo_bytes, jpeg, max_bytes=len(jpeg) - 1)

    def test_rejects_non_image_unsupported_formats_and_apng(self):
        for payload in (
            _make_image("GIF", (64, 64)),
            _make_image("WEBP", (64, 64)),
            b"<html><body><script>alert(1)</script></body></html>",
            b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
        ):
            with self.subTest(prefix=payload[:12]):
                self.assertValidationError("unsupported_format", validate_photo_bytes, payload)
        self.assertValidationError("animated_image", validate_photo_bytes, _make_apng())

    def test_rejects_decompression_bombs_and_corrupt_files(self):
        for dims in ((5000, 5000), (15000, 15000)):
            with self.subTest(dims=dims):
                self.assertValidationError("too_many_pixels", validate_photo_bytes, _make_png_header(*dims))
        self.assertValidationError("corrupt_image", validate_photo_bytes, _make_image("JPEG", (500, 500))[:-120])
        bad_png = bytearray(_make_image("PNG", (128, 128)))
        bad_png[-25] ^= 0xFF
        self.assertValidationError("corrupt_image", validate_photo_bytes, bytes(bad_png))
