import json

from integrations import gemini

from .test_gemini import MockGeminiTestCase


class PresellDefectTests(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        self.scratch = {
            "type": "SCRATCH",
            "location": "Sol bagian depan",
            "description": "Terlihat goresan tipis di dekat ujung sol.",
            "visibility": "CLEAR",
        }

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

    def test_insufficient_evidence_cannot_support_defects(self):
        self.answer.update(evidence_sufficient=False, defects=[self.scratch])
        for visible, angle in ((False, "unknown"), (True, "unknown"), (True, "front"), (True, "sole")):
            with self.subTest(visible=visible, angle=angle):
                self.answer.update(item_visible=visible, observed_angle=angle)
                with self.assertRaises(gemini.InvalidGeminiResponse):
                    self.inspect()
