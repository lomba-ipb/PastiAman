import json
from base64 import b64decode
from unittest.mock import Mock

from PIL import Image, ImageFilter, ImageOps

from . import agent
from .test_gemini import SIDE, assessments
from .test_postsell_visual import PostsellVisualCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE, encode


class PostsellOrientationTests(PostsellVisualCase):
    def test_both_side_requests_explain_direction_relative_to_the_heel(self):
        for angle in ("left", "right"):
            with self.subTest(angle=angle):
                self.answer["observed_angle"] = angle
                self.check_view(self.photo, angle)
                instruction = json.loads(self.requests[0].content)["system_instruction"]
                self.assertRegex(instruction, r"TOE di kiri HEEL\b.*\bleft\b")
                self.assertRegex(instruction, r"TOE di kanan HEEL\b.*\bright\b")
                self.assertIn("unknown", instruction)

    def test_original_and_mirror_keep_their_own_bytes_and_evidence_references(self):
        for path in (INTACT_SHOE, DAMAGED_SHOE):
            original = path.read_bytes()
            with Image.open(path) as shoe:
                mirror = encode(ImageOps.mirror(shoe))
            for angle, data in (("right", original), ("left", mirror)):
                with self.subTest(shoe=path.name, angle=angle):
                    self.answer["observed_angle"] = angle
                    result = self.check_view(data, angle)
                    self.assertEqual(result.status, "READY_FOR_COMPARISON")
                    self.assertEqual(result.report.observed_angle, angle)
                    self.assertEqual(result.local.pair.presell_id, f"before-{angle}")
                    self.assertEqual(result.local.pair.postsell_id, f"delivery-{angle}")
                    body = json.loads(self.requests[0].content)
                    message, = body["input"]
                    photo, = message["content"]
                    self.assertEqual(b64decode(photo["data"]), data)
            self.assertEqual(path.read_bytes(), original)

    def test_complete_views_cannot_pass_as_the_opposite_side(self):
        with Image.open(INTACT_SHOE) as shoe:
            mirror = encode(ImageOps.mirror(shoe))
        for requested, observed, data in (
            ("left", "right", INTACT_SHOE.read_bytes()), ("right", "left", mirror),
        ):
            with self.subTest(requested=requested):
                self.answer["observed_angle"] = observed
                result = self.check_view(data, requested)
                self.assertEqual(result.report.observed_angle, observed)
                self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", "WRONG_ANGLE"))

    def test_off_center_mirror_is_accepted_only_with_clear_direction(self):
        with Image.open(INTACT_SHOE) as shoe:
            data = encode(ImageOps.mirror(shoe.crop((0, 180, shoe.width, shoe.height))))
        self.answer["observed_angle"] = "left"
        self.assertEqual(self.check_view(data, "left").status, "READY_FOR_COMPARISON")
        self.answer["observed_angle"] = "unknown"
        self.function_name = "request_view"
        result = self.check_view(data, "left")
        self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", "UNKNOWN_ANGLE"))

    def test_cropped_regions_take_priority_over_disputed_or_unknown_direction(self):
        with Image.open(INTACT_SHOE) as shoe:
            toe_cut = encode(ImageOps.mirror(shoe.crop((0, 0, shoe.width * 2 // 3, shoe.height))))
            heel_cut = encode(shoe.crop((shoe.width // 3, 0, shoe.width, shoe.height)))
        self.function_name = "request_view"
        for requested, observed, data, region in (
            ("left", "right", toe_cut, "TOE"), ("right", "unknown", heel_cut, "HEEL"),
        ):
            with self.subTest(region=region):
                regions = assessments(SIDE, MIDSOLE="PARTIAL", **{region: "MISSING"})
                self.answer.update(observed_angle=observed, regions=regions)
                result = self.check_view(data, requested)
                self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", "INCOMPLETE_VIEW"))
                self.assertEqual(result.report.model_dump(), self.answer)

    def test_blurred_mirror_stops_before_gemini(self):
        with Image.open(INTACT_SHOE) as shoe:
            data = encode(ImageOps.mirror(shoe).filter(ImageFilter.GaussianBlur(6)))
        storage = Mock(return_value=data)
        result = agent.inspect_postsell_view(self.pairing, "left", storage)
        self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", "POSSIBLE_BLUR"))
        storage.assert_called_once_with("delivery-left")
        self.client_factory.assert_not_called()
