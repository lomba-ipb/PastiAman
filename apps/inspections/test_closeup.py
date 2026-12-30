import json
from base64 import b64decode

from PIL import Image, ImageFilter

from integrations import gemini

from . import tools
from .test_gemini import MockGeminiTestCase
from .test_quality import DAMAGED_SHOE, encode, striped_photo


class DefectCloseupTests(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        self.answer = {
            "item_visible": True,
            "detail_clear": True,
            "observation": "Bagian samping sepatu terlihat jelas.",
            "defects": [],
        }
        self.separation = {
            "type": "SEPARATION",
            "location": "Tepi sol depan",
            "description": "Tampak celah antara sol dan bagian atas sepatu.",
            "visibility": "CLEAR",
        }

    def test_cropped_detail_can_show_damage_without_a_guided_angle(self):
        with Image.open(DAMAGED_SHOE) as image:
            crop = encode(image.crop((768, 256, 1408, 896)), "JPEG")
        self.answer["defects"] = [{
            "type": "TEAR",
            "location": "Kanvas samping",
            "description": "Kain robek dengan benang terurai.",
            "visibility": "CLEAR",
        }]
        result = tools.inspect_defect_closeup("shoes", crop)

        self.assertTrue(result.detail_sufficient)
        self.assertIsNone(result.retake_reason)
        self.assertEqual(result.defects[0].model_dump(), self.answer["defects"][0])
        request, = self.requests
        body = json.loads(request.content)
        image_input = body["input"][0]["content"][0]
        self.assertEqual(image_input["mime_type"], "image/jpeg")
        self.assertEqual(b64decode(image_input["data"]), crop)
        self.assertEqual(set(body["response_format"]["schema"]["properties"]), set(self.answer))

    def test_clear_detail_can_have_no_findings_and_cannot_replace_a_sole_view(self):
        result = tools.inspect_defect_closeup("shoes", self.photo)
        self.assertTrue(result.detail_sufficient)
        self.assertEqual(result.defects, [])
        views = ["front", "back", "left", "right", "top"]
        self.assertEqual(tools.check_photo_coverage("shoes", views).missing_angles, ("sole",))
        with self.assertRaises(ValueError):
            tools.check_photo_coverage("shoes", [*views, "closeup"])
        with self.assertRaises(ValueError):
            tools.inspect_photo_view("shoes", "closeup", self.photo)
        self.assertEqual(len(self.requests), 1)

    def test_separation_and_uncertain_scratch_keep_their_own_visibility(self):
        scratch = {
            "type": "SCRATCH",
            "location": "Ujung sepatu",
            "description": "Garis tipis mungkin merupakan lipatan.",
            "visibility": "UNCERTAIN",
        }
        self.answer["defects"] = [self.separation, scratch]
        result = tools.inspect_defect_closeup("shoes", self.photo)
        self.assertEqual([d.model_dump() for d in result.defects], [self.separation, scratch])

    def test_absent_or_obscured_detail_needs_a_retake(self):
        for visible, reason in ((False, "ITEM_NOT_VISIBLE"), (True, "UNCLEAR_VIEW")):
            with self.subTest(visible=visible):
                self.answer.update(item_visible=visible, detail_clear=False, observation="Detail tidak jelas.")
                result = tools.inspect_defect_closeup("shoes", self.photo)
                self.assertEqual(result.retake_reason, reason)
                self.assertFalse(result.detail_sufficient)
                self.assertEqual(result.defects, [])

    def test_local_blur_withholds_findings_after_validating_the_report(self):
        with Image.open(DAMAGED_SHOE) as image:
            blurred = encode(image.filter(ImageFilter.GaussianBlur(6)))
        self.answer["defects"] = [self.separation]
        result = tools.inspect_defect_closeup("shoes", blurred)
        self.assertEqual(result.retake_reason, "POSSIBLE_BLUR")
        self.assertFalse(result.detail_sufficient)
        self.assertEqual(result.defects, [])

        self.answer["detail_clear"] = False
        with self.assertRaises(gemini.InvalidGeminiResponse):
            tools.inspect_defect_closeup("shoes", blurred)

    def test_rejects_malformed_or_contradictory_provider_reports(self):
        valid = self.answer
        for answer in (
            "invalid JSON", {}, valid | {"detail_clear": "true"},
            valid | {"item_visible": False}, valid | {"observation": " "},
            valid | {"item_visible": False, "detail_clear": False, "defects": [self.separation]},
            valid | {"detail_sufficient": True}, valid | {"retake_reason": None},
            valid | {"observed_angle": "right"}, valid | {"defects": [self.separation] * 6},
            valid | {"defects": [self.separation | {"type": "FRAUD"}]},
        ):
            with self.subTest(answer=answer), self.assertRaises(gemini.InvalidGeminiResponse):
                self.answer = answer
                tools.inspect_defect_closeup("shoes", self.photo)

    def test_invalid_inputs_never_reach_gemini(self):
        for category, photo in (
            ("camera", self.photo), ("shoes", b"bad"), ("shoes", encode(striped_photo((479, 640)))),
        ):
            with self.subTest(category=category), self.assertRaises(ValueError):
                tools.inspect_defect_closeup(category, photo)
        self.client_factory.assert_not_called()

    def test_provider_timeout_is_not_a_retake_or_an_automatic_retry(self):
        self.code = 0
        with self.assertRaises(gemini.GeminiUnavailable):
            tools.inspect_defect_closeup("shoes", self.photo)
        self.assertEqual(len(self.requests), 1)
