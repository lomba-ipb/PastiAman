from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from PIL import Image, ImageEnhance, ImageFilter

from . import schemas, tools
from .test_pairing import PostsellPairingCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE, encode


class PostsellQualityTests(PostsellPairingCase):
    def setUp(self):
        super().setUp()
        self.pairing = self.pair()
        self.enterContext(patch("integrations.gemini.request_image_function", side_effect=AssertionError))

    def check(self, data):
        storage = Mock(return_value=data)
        result = tools.check_postsell_quality(self.pairing, "right", storage)
        storage.assert_called_once_with("delivery-right")
        self.assertEqual((result.deal_id, result.revision_id), ("deal", "r2"))
        self.assertEqual((result.pair.angle, result.pair.presell_id, result.pair.postsell_id),
                         ("right", "photo-right", "delivery-right"))
        return result

    def test_intact_and_damaged_originals_both_pass_without_assessing_damage(self):
        original = self.pairing.model_dump()
        for path in (INTACT_SHOE, DAMAGED_SHOE):
            with self.subTest(photo=path.name):
                data = path.read_bytes()
                result = self.check(data)
                self.assertEqual(result.status, "READY_FOR_VISUAL_CHECK")
                self.assertIsNone(result.retake_reason)
                self.assertEqual(result.quality.issues, ())
                self.assertEqual((result.quality.width, result.quality.height), (1536, 1024))
                self.assertEqual(data, path.read_bytes())
        self.assertEqual(self.pairing.model_dump(), original)

    def test_missing_delivery_skips_storage_even_with_detail(self):
        pairing = self.pair(postsell=(*self.after[:-1], self.photo("POSTSELL", None)))
        storage = Mock()
        result = tools.check_postsell_quality(pairing, "sole", storage)
        self.assertEqual(result.status, "MISSING_POSTSELL")
        self.assertIsNone(result.quality)
        self.assertIsNone(result.retake_reason)
        storage.assert_not_called()

    def test_quality_measurements_must_match_delivery_presence(self):
        measured = self.check(INTACT_SHOE.read_bytes())
        missing = self.pair(postsell=()).pairs[3]
        for pair, quality in ((measured.pair, None), (missing, measured.quality)):
            with self.assertRaises(ValueError):
                schemas.PostsellQuality(deal_id="deal", revision_id="r2", pair=pair, quality=quality)

    def test_ambiguous_or_unrelated_references_never_reach_storage(self):
        storage = Mock()
        pairs = self.pairing.pairs
        for angle, changes in (
            ("unknown", {}), ("front", {"pairs": pairs[1:]}), ("front", {"pairs": (*pairs, pairs[0])}),
            ("front", {"postsell_closeup_ids": ("delivery-front",)}),
            ("front", {"pairs": (pairs[0].model_copy(update={"postsell_id": "photo-right"}), *pairs[1:])}),
        ):
            with self.subTest(angle=angle, changes=changes), self.assertRaises(ValueError):
                tools.check_postsell_quality(self.pairing.model_copy(update=changes), angle, storage)
        storage.assert_not_called()

    def test_blurred_delivery_requires_retake_even_when_decodable(self):
        for path in (INTACT_SHOE, DAMAGED_SHOE):
            with self.subTest(photo=path.name), Image.open(path) as photo:
                result = self.check(encode(photo.filter(ImageFilter.GaussianBlur(6))))
                self.assertTrue(result.quality.is_usable)
                self.assertEqual(result.status, "RETAKE_REQUIRED")
                self.assertEqual(result.retake_reason, "POSSIBLE_BLUR")

    def test_exposure_alone_is_advisory(self):
        with Image.open(INTACT_SHOE) as photo:
            brightness = ImageEnhance.Brightness(photo.convert("RGB"))
            for factor, warning in ((0.25, "TOO_DARK"), (4, "TOO_BRIGHT")):
                result = self.check(encode(brightness.enhance(factor)))
                self.assertEqual(result.quality.issues, (warning,))
                self.assertEqual(result.status, "READY_FOR_VISUAL_CHECK")
                self.assertIsNone(result.retake_reason)

    def test_local_rejections_take_priority_over_blur(self):
        with Image.open(DAMAGED_SHOE) as photo:
            small = photo.resize((480, 320)).filter(ImageFilter.GaussianBlur(6))
            samples = (
                (b"", "INVALID_IMAGE"), (b"not an image", "INVALID_IMAGE"),
                (encode(small, "GIF"), "INVALID_IMAGE"), (encode(small, "JPEG"), "LOW_RESOLUTION"),
                (bytes(10 * 1024 * 1024 + 1), "IMAGE_TOO_LARGE"),
                (encode(Image.new("1", (5000, 4001))), "IMAGE_TOO_LARGE"),
            )
        for data, reason in samples:
            with self.subTest(reason=reason):
                result = self.check(data)
                self.assertEqual(result.status, "RETAKE_REQUIRED")
                self.assertEqual(result.retake_reason, reason)

    def test_storage_failures_are_sanitized_and_do_not_request_retakes(self):
        for storage, code in (
            (Mock(side_effect=TimeoutError("private")), "EVIDENCE_UNAVAILABLE"),
            (Mock(side_effect=FileNotFoundError("private")), "EVIDENCE_MISSING"),
            (Mock(side_effect=KeyError("private")), "EVIDENCE_MISSING"),
            (Mock(return_value=None), "EVIDENCE_MISSING"),
        ):
            with self.subTest(code=code):
                failure = tools.check_postsell_quality(self.pairing, "right", storage)
                self.assertEqual(failure, schemas.InspectionFailure(error_code=code))
                storage.assert_called_once_with("delivery-right")

    def test_denied_reads_stop_without_exposing_storage_details(self):
        for error in (PermissionDenied, PermissionError):
            with self.subTest(error=error), self.assertRaises(PermissionDenied) as denied:
                tools.check_postsell_quality(self.pairing, "right", Mock(side_effect=error("private")))
            self.assertNotIn("private", str(denied.exception))

    def test_storage_outage_can_be_retried_explicitly_with_the_same_delivery_jpeg(self):
        with Image.open(INTACT_SHOE) as photo:
            jpeg = encode(photo.convert("RGB"), "JPEG")
        storage = Mock(side_effect=[OSError("unavailable"), jpeg])
        failure = tools.check_postsell_quality(self.pairing, "right", storage)
        self.assertEqual(failure.error_code, "EVIDENCE_UNAVAILABLE")
        storage.assert_called_once_with("delivery-right")
        result = tools.check_postsell_quality(self.pairing, "right", storage)
        self.assertEqual(result.status, "READY_FOR_VISUAL_CHECK")
        self.assertEqual(result.pair.postsell_id, "delivery-right")
        storage.assert_called_with("delivery-right")
