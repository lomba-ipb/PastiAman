import json
from base64 import b64decode

from PIL import Image, ImageFilter

from integrations import gemini

from .test_gemini import SIDE, SOLE, MockGeminiTestCase, assessments
from .test_quality import DAMAGED_SHOE, INTACT_SHOE, encode
from .tools import check_image_quality, inspect_photo_view


class PresellDefectTests(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        self.scratch = {
            "type": "SCRATCH",
            "location": "Sol bagian depan",
            "description": "Terlihat goresan tipis di dekat ujung sol.",
            "visibility": "CLEAR",
        }

    def inspect_right_view(self, photo):
        result = inspect_photo_view("shoes", "right", photo)
        request, = self.requests
        body = json.loads(request.content)
        self.assertIn("right", body["system_instruction"])
        self.assertEqual(b64decode(body["input"][0]["content"][0]["data"]), photo)
        self.assertEqual(result.observed_angle, "right")
        return result

    def test_damaged_shoe_with_mocked_tear_and_scuff(self):
        self.answer.update(
            observed_angle="right",
            regions=assessments(SIDE),
            observation="Sisi kanan sepatu terlihat jelas.",
            defects=[
                {
                    "type": "TEAR",
                    "location": "Kanvas samping di atas sol depan",
                    "description": "Sobekan mendatar memperlihatkan lapisan dalam dan benang lepas.",
                    "visibility": "CLEAR",
                },
                {
                    "type": "SCUFF",
                    "location": "Karet putih di ujung sepatu",
                    "description": "Terlihat bekas gesekan berwarna abu-abu.",
                    "visibility": "CLEAR",
                },
            ],
        )
        result = self.inspect_right_view(DAMAGED_SHOE.read_bytes())
        self.assertEqual([defect.type for defect in result.defects], ["TEAR", "SCUFF"])

    def test_intact_shoe_framing_with_mocked_view_assessments(self):
        with Image.open(INTACT_SHOE) as image:
            # Remove only the top margin, then separately remove the front third.
            off_center = image.crop((0, 180, image.width, image.height))
            toe_cut_off = image.crop((0, 0, image.width * 2 // 3, image.height))

        cropped = {"TOE": "MISSING", "SIDE_PANEL": "PARTIAL", "MIDSOLE": "PARTIAL"}
        for name, photo, statuses, observation in (
            ("full", INTACT_SHOE.read_bytes(), {}, "Tidak tampak kerusakan pada sisi kanan."),
            ("off-center", encode(off_center), {}, "Sisi kanan terlihat utuh di bagian atas foto."),
            ("cut off", encode(toe_cut_off), cropped, "Ujung sepatu terpotong. Foto ulang sisi kanan."),
        ):
            with self.subTest(framing=name):
                self.requests.clear()
                self.assertEqual(check_image_quality(photo).issues, ())
                self.answer.update(
                    observed_angle="right", regions=assessments(SIDE, **statuses),
                    observation=observation, defects=[],
                )
                result = self.inspect_right_view(photo)
                self.assertEqual(result.evidence_sufficient, name != "cut off")
                if name == "cut off":
                    self.assertEqual(result.retake_reason, "INCOMPLETE_VIEW")
                    self.assertEqual(result.missing_regions, ["TOE"])
                    self.assertEqual(result.partial_regions, ["SIDE_PANEL", "MIDSOLE"])
                self.assertEqual(result.defects, [])
                self.assertEqual(result.observation, observation)

    def test_single_scratch_and_view_are_checked_in_one_request(self):
        self.answer["defects"] = [self.scratch]
        result = self.inspect()

        self.assertEqual(result.observed_angle, "sole")
        self.assertTrue(result.evidence_sufficient)
        self.assertEqual(len(result.defects), 1)
        self.assertEqual(result.defects[0].model_dump(), self.scratch)
        self.assertEqual(len(self.requests), 1)
        body = json.loads(self.requests[0].content)
        schema = body["response_format"]["schema"]
        self.assertIn("defects", schema["required"])
        self.assertEqual(schema["properties"]["defects"]["maxItems"], 5)

    def test_uncertain_observation_stays_distinct_from_clear_scratch(self):
        possible_stain = {
            "type": "STAIN",
            "location": "Sol bagian tumit",
            "description": "Bercak gelap mungkin merupakan bayangan.",
            "visibility": "UNCERTAIN",
        }
        self.answer["defects"] = [self.scratch, possible_stain]
        first, second = self.inspect().defects

        self.assertEqual(first.visibility, "CLEAR")
        self.assertEqual(second.model_dump(), possible_stain)

    def test_sufficient_view_can_have_no_visible_defects(self):
        result = self.inspect()
        self.assertTrue(result.evidence_sufficient)
        self.assertEqual(result.defects, [])

    def test_missing_defects_is_not_an_empty_assessment(self):
        del self.answer["defects"]
        with self.assertRaises(gemini.InvalidGeminiResponse):
            self.inspect()

    def test_all_supported_defect_types(self):
        for kind in ("SCRATCH", "SCUFF", "STAIN", "TEAR", "SOLE_WEAR", "SEPARATION", "OTHER"):
            with self.subTest(kind=kind):
                self.answer["defects"] = [self.scratch | {"type": kind}]
                self.assertEqual(self.inspect().defects[0].type, kind)

    def test_five_observations_are_accepted_but_six_are_not_truncated(self):
        self.answer["defects"] = [
            self.scratch | {"location": f"Alur sol ke-{n}"} for n in range(1, 6)
        ]
        self.assertEqual(len(self.inspect().defects), 5)
        self.answer["defects"].append(self.scratch)
        with self.assertRaises(gemini.InvalidGeminiResponse):
            self.inspect()

    def test_observation_text_is_trimmed_and_accepts_the_length_limits(self):
        self.answer["defects"] = [
            self.scratch | {"location": " " + "a" * 100, "description": "b" * 300 + " "}
        ]
        defect = self.inspect().defects[0]
        self.assertEqual(defect.location, "a" * 100)
        self.assertEqual(defect.description, "b" * 300)

    def test_invalid_observation_rejects_the_entire_response(self):
        for invalid in (
            {"type": "KNOWN_DEFECT"},
            {"visibility": "CONFIRMED"},
            {"location": "  "},
            {"location": "a" * 101},
            {"description": ""},
            {"description": "b" * 301},
            {"description": 123},
            {"fault": "seller"},
            {"approved": True},
        ):
            with self.subTest(invalid=invalid):
                self.answer["defects"] = [self.scratch, self.scratch | invalid]
                with self.assertRaises(gemini.InvalidGeminiResponse):
                    self.inspect()

    def test_blur_withholds_defects_but_does_not_hide_invalid_reports(self):
        with Image.open(DAMAGED_SHOE) as image:
            blurred = encode(image.filter(ImageFilter.GaussianBlur(6)))
        self.answer.update(observed_angle="right", regions=assessments(SIDE), defects=[self.scratch])
        result = self.inspect_right_view(blurred)
        self.assertEqual(result.defects, [])
        self.assertEqual(result.retake_reason, "POSSIBLE_BLUR")
        self.assertFalse(result.evidence_sufficient)

        self.answer["regions"] = assessments(SIDE, TOE="MISSING")
        with self.assertRaises(gemini.InvalidGeminiResponse):
            inspect_photo_view("shoes", "right", blurred)

    def test_insufficient_evidence_cannot_support_defects(self):
        self.answer.update(regions=assessments(SOLE, "MISSING"), defects=[self.scratch])
        for visible, angle in ((False, "unknown"), (True, "unknown"), (True, "front"), (True, "sole")):
            with self.subTest(visible=visible, angle=angle):
                self.answer.update(item_visible=visible, observed_angle=angle)
                with self.assertRaises(gemini.InvalidGeminiResponse):
                    self.inspect()
