import json
from base64 import b64decode
from unittest.mock import Mock, patch

from PIL import Image, ImageFilter

from integrations import gemini

from . import agent, schemas, tools
from .test_agent import ANGLES, SCRATCH, guided, view
from .test_gemini import SIDE, MockGeminiTestCase, assessments
from .test_quality import DAMAGED_SHOE, INTACT_SHOE, encode, striped_photo


class ComparisonGeminiTests(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        other = schemas.SummaryFinding(**guided("left").model_dump(), **SCRATCH.model_dump())
        other = other.model_copy(update={"description": "Catatan sisi lain"})
        scratch = schemas.SummaryFinding(**guided("right").model_dump(), **SCRATCH.model_dump())
        self.pairing = schemas.PostsellPairing(
            deal_id="deal", revision_id="r2", known_defects=(other, scratch),
            presell_closeup_ids=(), postsell_closeup_ids=(),
            pairs=tuple(schemas.PhotoPair(angle=a, presell_id=f"photo-{a}", postsell_id=f"delivery-{a}")
                        for a in ANGLES),
        )
        self.baseline = schemas.PresellProgress(
            deal_id="deal", revision_id="r2", photos=tuple(map(guided, ANGLES)),
            results={"photo-right": view("right", defects=[SCRATCH])},
        )
        self.answer = {"observations": [dict(region=r, observation="NO_VISIBLE_CHANGE") for r in SIDE]}

    def eligible(self, data):
        report = dict(item_visible=True, observed_angle="right", regions=assessments(SIDE))
        with patch.object(gemini, "request_image_function", return_value=("record_view_observations", report)):
            return agent.inspect_postsell_pair(self.pairing, "right", self.baseline, lambda key: data)

    def compare(self, before, after):
        originals = {"delivery-right": after, "photo-right": before}
        return tools.compare_photo_pair(self.pairing, self.eligible(after), originals)

    def test_sends_two_originals_in_stage_order_and_allows_only_comparison(self):
        before, after = INTACT_SHOE.read_bytes(), DAMAGED_SHOE.read_bytes()
        self.answer["observations"][3].update(observation="DEFECT_ONLY_ON_DELIVERY", defect_type="SEPARATION")
        result = self.compare(before, after)
        finding = result.findings[3]
        self.assertEqual((finding.classification, finding.defect_type), ("POSSIBLE_NEW_DEFECT", "SEPARATION"))
        self.assertEqual((finding.presell_id, finding.postsell_id), ("photo-right", "delivery-right"))
        request, = self.requests
        body = json.loads(request.content)
        message, = body["input"]
        images = [part for part in message["content"] if part["type"] == "image"]
        self.assertEqual([b64decode(part["data"]) for part in images], [before, after])
        self.assertFalse(body["store"])
        self.assertEqual(request.extensions["timeout"]["read"], 7)
        tool, = body["tools"]
        self.assertEqual(tool["name"], "record_comparison_observations")
        self.assertEqual(tool["parameters"]["required"], ["observations"])
        self.assertEqual(body["generation_config"]["tool_choice"]["allowed_tools"],
                         {"mode": "any", "tools": ["record_comparison_observations"]})
        for value in ("right", *SIDE):
            self.assertIn(value, body["system_instruction"])

    def test_known_defect_keeps_its_original_index_and_excludes_other_photos(self):
        data = DAMAGED_SHOE.read_bytes()
        self.answer["observations"][0].update(
            observation="APPROVED_DEFECT_VISIBLE", defect_type="SCRATCH", known_defect_index=1,
        )
        result = self.compare(data, data)
        self.assertEqual(result.findings[0].classification, "KNOWN_DEFECT")
        self.assertEqual(result.findings[0].known_defect, self.pairing.known_defects[1])
        body = json.loads(self.requests[0].content)
        context, = [p["text"] for p in body["input"][0]["content"] if p["type"] == "text"]
        self.assertEqual(json.loads(context), [SCRATCH.model_dump() | {"known_defect_index": 1}])
        self.assertNotIn(SCRATCH.description, body["system_instruction"])
        for value in (b"Catatan sisi lain", b"photo-right", b"delivery-right"):
            self.assertNotIn(value, self.requests[0].content)

    def test_mixed_formats_keep_independent_mime_types_and_original_bytes(self):
        with Image.open(INTACT_SHOE) as image:
            jpeg = encode(image.convert("RGB"), "JPEG", quality=95)
        png = INTACT_SHOE.read_bytes()
        for before, after, types in (
            (jpeg, png, ["image/jpeg", "image/png"]), (png, jpeg, ["image/png", "image/jpeg"]),
        ):
            self.requests.clear()
            result = self.compare(before, after)
            self.assertEqual([f.classification for f in result.findings], ["UNCHANGED"] * 4)
            request, = self.requests
            content = json.loads(request.content)["input"][0]["content"]
            images = [p for p in content if p["type"] == "image"]
            self.assertEqual([p["mime_type"] for p in images], types)
            self.assertEqual([b64decode(p["data"]) for p in images], [before, after])

    def test_uncertain_differences_remain_scoped_to_their_regions(self):
        for row, observation in zip(self.answer["observations"], (
            "UNCLEAR_DETAIL", "LIGHTING_DIFFERENCE", "DESIGN_DIFFERENCE", "NO_VISIBLE_CHANGE",
        )):
            row["observation"] = observation
        result = self.compare(DAMAGED_SHOE.read_bytes(), INTACT_SHOE.read_bytes())
        self.assertEqual([f.classification for f in result.findings], [
            "INSUFFICIENT_EVIDENCE", "INSUFFICIENT_EVIDENCE", "POSSIBLE_ITEM_MISMATCH", "UNCHANGED",
        ])

    def test_ineligible_and_stale_decisions_stop_before_reading_originals(self):
        originals = Mock(spec=dict)
        originals.get.side_effect = AssertionError("Unexpected original access")
        for decision in (self.eligible(b""), self.eligible(self.photo).model_copy(update={"revision_id": "old"})):
            with self.assertRaises(ValueError):
                tools.compare_photo_pair(self.pairing, decision, originals)
        self.client_factory.assert_not_called()

    def test_missing_or_unusable_originals_never_reach_gemini(self):
        decision = self.eligible(self.photo)
        originals = {"photo-right": self.photo, "delivery-right": self.photo}
        blurred = encode(striped_photo().filter(ImageFilter.GaussianBlur(15)))
        for key in originals:
            for invalid in (None, b"not an image", blurred):
                with self.subTest(key=key, invalid=type(invalid)), self.assertRaises(ValueError):
                    data = originals.copy()
                    if invalid is None:
                        del data[key]
                    else:
                        data[key] = invalid
                    tools.compare_photo_pair(self.pairing, decision, data)
        self.client_factory.assert_not_called()

    def test_invalid_native_calls_and_observations_fail_without_retry(self):
        call = dict(type="function_call", id="c1", name="record_comparison_observations", arguments=self.answer)
        rows = self.answer["observations"]
        wrong = rows[0] | dict(observation="APPROVED_DEFECT_VISIBLE", defect_type="SCRATCH", known_defect_index=0)
        cases = [[], [call, call], [call | {"name": "request_view"}]]
        for bad in (rows[:-1], [*rows[:-1], rows[0]], [wrong, *rows[1:]]):
            cases.append([call | {"arguments": {"observations": bad}}])
        for steps in cases:
            self.raw_body = json.dumps({"status": "requires_action", "steps": steps}).encode()
            self.requests.clear()
            with self.assertRaises(gemini.InvalidGeminiResponse):
                self.compare(self.photo, self.photo)
            self.assertEqual(len(self.requests), 1)

    def test_timeout_and_rate_limit_preserve_retry_hints_without_repeating_requests(self):
        self.retry_after = "30"
        for self.code, delay in ((0, None), (429, 30)):
            self.requests.clear()
            with self.assertRaises(gemini.GeminiUnavailable) as caught:
                self.compare(self.photo, self.photo)
            self.assertEqual(caught.exception.retry_after, delay)
            self.assertEqual(len(self.requests), 1)
