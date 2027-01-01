from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase
from PIL import Image, ImageDraw, ImageFilter

from .tools import check_image_quality

TEST_DATA = Path(__file__).with_name("testdata")
DAMAGED_SHOE = TEST_DATA / "generated-shoe-right.png"
INTACT_SHOE = TEST_DATA / "generated-shoe-intact-right.png"


def encode(image, image_format="PNG", **options):
    buffer = BytesIO()
    image.save(buffer, image_format, **options)
    return buffer.getvalue()


def striped_photo(size=(640, 480)):
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    for x in range(0, image.width, 32):
        draw.rectangle((x, 0, x + 15, image.height - 1), fill="black")
    return image


class ImageQualityTests(SimpleTestCase):
    def test_unreadable_or_unsupported_images_have_no_measurements(self):
        image = striped_photo()
        samples = (
            b"",
            b"not an image",
            encode(image, "GIF"),
            encode(image, "JPEG")[:-100],
            encode(image)[:-30],
            encode(image, save_all=True, append_images=[Image.new("RGB", image.size)]),
        )
        for index, data in enumerate(samples):
            with self.subTest(sample=index):
                result = check_image_quality(data)
                self.assertFalse(result.is_usable)
                self.assertFalse(result.needs_review)
                self.assertEqual(result.issues, ("INVALID_IMAGE",))
                self.assertIsNone(result.width)
                self.assertIsNone(result.height)
                self.assertIsNone(result.brightness)
                self.assertIsNone(result.sharpness)

    def test_file_limit_applies_before_opening_the_image(self):
        data = encode(striped_photo()).ljust(10 * 1024 * 1024 + 1, b"\0")
        with patch.object(Image, "open", side_effect=AssertionError("Opened oversized file")):
            result = check_image_quality(data)
        self.assertFalse(result.is_usable)
        self.assertEqual(result.issues, ("IMAGE_TOO_LARGE",))

    def test_pixel_limit_applies_before_decoding(self):
        data = encode(Image.new("1", (5000, 4001)))
        with patch("PIL.PngImagePlugin.PngImageFile.load", side_effect=AssertionError):
            result = check_image_quality(data)
        self.assertFalse(result.is_usable)
        self.assertEqual(result.issues, ("IMAGE_TOO_LARGE",))

    def test_short_side_below_480_requires_a_retake(self):
        result = check_image_quality(encode(striped_photo((479, 640))))
        self.assertFalse(result.is_usable)
        self.assertIn("LOW_RESOLUTION", result.issues)

    def test_jpeg_dimensions_follow_exif_orientation(self):
        exif = Image.Exif()
        exif[274] = 6  # Rotate 90 degrees clockwise.
        data = encode(striped_photo(), "JPEG", exif=exif)
        result = check_image_quality(data)
        self.assertEqual((result.width, result.height), (480, 640))
        self.assertTrue(result.is_usable)

    def test_sharp_photo_at_minimum_short_side_passes(self):
        result = check_image_quality(encode(striped_photo()))
        self.assertTrue(result.is_usable)
        self.assertFalse(result.needs_review)
        self.assertEqual(result.issues, ())
        self.assertEqual(result.brightness, 127.5)

    def test_blur_reduces_sharpness_and_only_triggers_a_warning(self):
        for name, data in (
            ("stripes", encode(striped_photo())),
            ("damaged shoe", DAMAGED_SHOE.read_bytes()),
            ("intact shoe", INTACT_SHOE.read_bytes()),
        ):
            with self.subTest(image=name), Image.open(BytesIO(data)) as image:
                sharp = check_image_quality(data)
                blurred = check_image_quality(encode(image.filter(ImageFilter.GaussianBlur(6))))
                self.assertEqual(sharp.issues, ())
                self.assertLess(blurred.sharpness, sharp.sharpness)
                self.assertEqual(blurred.issues, ("POSSIBLE_BLUR",))
                self.assertTrue(blurred.is_usable)
                self.assertTrue(blurred.needs_review)

    def test_exposure_warnings_are_advisory_and_exclude_the_boundaries(self):
        for level, warnings in (
            (44, ("TOO_DARK",)),
            (45, ()),
            (220, ()),
            (221, ("TOO_BRIGHT",)),
        ):
            with self.subTest(level=level):
                data = encode(Image.new("L", (640, 480), level))
                result = check_image_quality(data)
                self.assertTrue(result.is_usable)
                self.assertTrue(result.needs_review)
                self.assertEqual(result.brightness, level)
                self.assertEqual(result.issues, (*warnings, "POSSIBLE_BLUR"))

    def test_small_dark_photo_reports_all_issues_but_requires_retake(self):
        result = check_image_quality(encode(Image.new("RGB", (1, 1))))
        self.assertEqual(result.issues, ("LOW_RESOLUTION", "TOO_DARK", "POSSIBLE_BLUR"))
        self.assertFalse(result.is_usable)
        self.assertFalse(result.needs_review)

    def test_transparent_pixels_are_measured_against_white(self):
        data = encode(Image.new("RGBA", (640, 480), (0, 0, 0, 0)))
        result = check_image_quality(data)
        self.assertEqual(result.brightness, 255)
        self.assertIn("TOO_BRIGHT", result.issues)

    def test_16_bit_mid_gray_is_not_overexposed(self):
        data = encode(Image.new("I;16", (640, 480), 32768))
        result = check_image_quality(data)
        self.assertAlmostEqual(result.brightness, 128, delta=1)
        self.assertNotIn("TOO_BRIGHT", result.issues)

    def test_repeated_analysis_preserves_original_data_and_dimensions(self):
        data = encode(striped_photo((1280, 960)))
        original = memoryview(data).tobytes()
        first = check_image_quality(data)
        self.assertEqual((first.width, first.height), (1280, 960))
        self.assertEqual(first, check_image_quality(data))
        self.assertEqual(data, original)
