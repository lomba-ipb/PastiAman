import json

from PIL import Image, ImageFilter

from integrations import gemini

from .test_gemini import SIDE, SOLE, MockGeminiTestCase, assessments
from .test_quality import INTACT_SHOE, encode
from .tools import inspect_photo_view


class ShoeFramingTests(MockGeminiTestCase):
    def test_each_angle_requests_its_own_regions_once_and_accepts_any_order(self):
        for angle, names in (
            ("front", ("TOE_BOX", "FRONT_OUTSOLE_EDGE")),
            ("back", ("HEEL_COUNTER", "REAR_OUTSOLE_EDGE")),
            ("left", SIDE),
            ("right", SIDE),
            ("top", ("TOE_BOX", "UPPER", "OPENING")),
            ("sole", SOLE),
        ):
            with self.subTest(angle=angle):
                self.requests.clear()
                self.answer.update(observed_angle=angle, regions=assessments(reversed(names)))
                result = inspect_photo_view("shoes", angle, self.photo)
                self.assertTrue(result.evidence_sufficient)
                self.assertIsNone(result.retake_reason)
                request, = self.requests
                body = json.loads(request.content)
                for name in names:
                    self.assertIn(name, body["system_instruction"])
                schema = body["response_format"]["schema"]
                self.assertIn("regions", schema["required"])
                self.assertNotIn("evidence_sufficient", schema["properties"])
                self.assertNotIn("retake_reason", schema["properties"])

    def test_one_obstructed_or_unclear_region_blocks_an_otherwise_clear_view(self):
        for name, status, reason in (
            ("HEEL", "MISSING", "INCOMPLETE_VIEW"),
            ("SIDE_PANEL", "MISSING", "INCOMPLETE_VIEW"),
            ("MIDSOLE", "PARTIAL", "INCOMPLETE_VIEW"),
            ("TOE", "UNCLEAR", "UNCLEAR_VIEW"),
        ):
            with self.subTest(region=name):
                self.answer.update(observed_angle="right", regions=assessments(SIDE, **{name: status}))
                result = inspect_photo_view("shoes", "right", self.photo)
                self.assertFalse(result.evidence_sufficient)
                self.assertEqual(result.retake_reason, reason)

    def test_missing_tread_is_a_retake_not_a_provider_error(self):
        self.answer["regions"] = assessments(SOLE, MIDFOOT_TREAD="MISSING")
        result = self.inspect()
        self.assertEqual(result.missing_regions, ["MIDFOOT_TREAD"])
        self.assertFalse(result.evidence_sufficient)

    def test_blurred_shoe_can_return_unknown_without_guessing_a_side(self):
        with Image.open(INTACT_SHOE) as image:
            blurred = encode(image.filter(ImageFilter.GaussianBlur(6)))
        self.answer.update(
            observed_angle="unknown", regions=assessments(SIDE, "UNCLEAR"),
            observation="Foto buram. Arah sepatu tidak jelas.",
        )
        result = inspect_photo_view("shoes", "right", blurred)
        self.assertEqual(result.retake_reason, "UNKNOWN_ANGLE")
        self.assertEqual(result.unclear_regions, list(SIDE))
        self.assertEqual(result.defects, [])

    def test_complete_regions_cannot_override_a_wrong_or_unknown_angle(self):
        for angle in ("left", "unknown"):
            with self.subTest(angle=angle):
                self.answer.update(observed_angle=angle, regions=assessments(SIDE))
                result = inspect_photo_view("shoes", "right", self.photo)
                self.assertFalse(result.evidence_sufficient)

    def test_malformed_region_reports_are_provider_errors(self):
        first, middle, last = assessments(SOLE)
        for regions in (
            [], [first, middle], [first, middle, middle], [first, middle, last, last],
            [first, middle, last | {"region": "TOE"}],
            [first, middle, last | {"region": "INVENTED"}],
            [first, middle, last | {"status": "OK"}],
            [first, middle, last | {"approved": True}],
            [first, middle, {"region": "HEEL_TREAD"}],
        ):
            with self.subTest(regions=regions), self.assertRaises(gemini.InvalidGeminiResponse):
                self.answer["regions"] = regions
                self.inspect()

        del self.answer["regions"]
        with self.assertRaises(gemini.InvalidGeminiResponse):
            self.inspect()
