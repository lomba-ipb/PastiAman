import json
from base64 import b64decode
from unittest.mock import Mock

from django.core.exceptions import PermissionDenied
from PIL import Image, ImageFilter

from . import agent, schemas
from .test_agent import ANGLES
from .test_gemini import SIDE, SOLE, MockGeminiTestCase, assessments
from .test_quality import DAMAGED_SHOE, INTACT_SHOE, encode


class PostsellVisualCase(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        self.pairing = schemas.PostsellPairing(
            deal_id="deal", revision_id="r2", known_defects=(),
            presell_closeup_ids=(), postsell_closeup_ids=("detail",),
            pairs=tuple(schemas.PhotoPair(
                angle=a, presell_id=f"before-{a}", postsell_id=f"delivery-{a}" if a != "back" else None,
            ) for a in ANGLES),
        )
        self.answer = dict(item_visible=True, observed_angle="right", regions=assessments(SIDE))

    def check_view(self, data, angle="right"):
        storage = Mock(return_value=data)
        self.requests.clear()
        result = agent.inspect_postsell_view(self.pairing, angle, storage)
        storage.assert_called_once_with(f"delivery-{angle}")
        self.assertEqual(len(self.requests), 1)
        return result


class PostsellVisualTests(PostsellVisualCase):
    def test_retake_proposal_cannot_be_restored_as_a_ready_view(self):
        ready = self.check_view(self.photo)
        with self.assertRaises(ValueError):
            schemas.PostsellView(
                local=ready.local, report=ready.report, function_name="request_view", retake_reason=None,
            )

    def test_complete_intact_damaged_and_off_center_views_are_ready_for_comparison(self):
        with Image.open(INTACT_SHOE) as shoe:
            off_center = encode(shoe.crop((0, 180, shoe.width, shoe.height)))
        for data in (INTACT_SHOE.read_bytes(), DAMAGED_SHOE.read_bytes(), off_center):
            result = self.check_view(data)
            self.assertEqual(result.status, "READY_FOR_COMPARISON")
            self.assertIsNone(result.retake_reason)
            self.assertEqual(result.function_name, "record_view_observations")
            self.assertEqual((result.local.deal_id, result.local.revision_id), ("deal", "r2"))
            self.assertEqual(result.local.pair, self.pairing.pairs[3])
            self.assertEqual(result.local.quality.width, 1536)
            self.assertEqual(result.report.model_dump(), self.answer)
            body = json.loads(self.requests[0].content)
            message, = body["input"]
            image, = message["content"]
            self.assertEqual(b64decode(image["data"]), data)
            self.assertFalse(body["store"])
            self.assertCountEqual([t["name"] for t in body["tools"]], ["record_view_observations", "request_view"])
            for tool in body["tools"]:
                self.assertCountEqual(tool["parameters"]["properties"], self.answer)
            self.assertNotIn(b"delivery-right", self.requests[0].content)

    def test_cropped_toe_outweighs_side_disagreement(self):
        with Image.open(INTACT_SHOE) as shoe:
            crop = encode(shoe.crop((0, 0, shoe.width * 2 // 3, shoe.height)))
        self.answer.update(observed_angle="left", regions=assessments(SIDE, TOE="MISSING", MIDSOLE="PARTIAL"))
        self.function_name = "request_view"
        result = self.check_view(crop)
        self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", "INCOMPLETE_VIEW"))
        self.assertEqual(result.function_name, "request_view")
        self.assertEqual(result.report.model_dump(), self.answer)

    def test_django_rejects_insufficient_observations_even_without_a_retake_proposal(self):
        for visible, angle, regions, reason in (
            (True, "left", assessments(SIDE), "WRONG_ANGLE"),
            (True, "unknown", assessments(SIDE), "UNKNOWN_ANGLE"),
            (True, "right", assessments(SIDE, HEEL="PARTIAL"), "INCOMPLETE_VIEW"),
            (True, "right", assessments(SIDE, MIDSOLE="UNCLEAR"), "UNCLEAR_VIEW"),
            (False, "unknown", assessments(SIDE, "MISSING"), "ITEM_NOT_VISIBLE"),
        ):
            with self.subTest(reason=reason):
                self.answer.update(item_visible=visible, observed_angle=angle, regions=regions)
                result = self.check_view(self.photo)
                self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", reason))

    def test_sole_requires_its_own_tread_regions(self):
        self.answer.update(observed_angle="sole", regions=assessments(SOLE, HEEL_TREAD="MISSING"))
        result = self.check_view(self.photo, "sole")
        self.assertEqual(result.retake_reason, "INCOMPLETE_VIEW")
        for region in SOLE:
            self.assertIn(region, json.loads(self.requests[0].content)["system_instruction"])

    def test_missing_local_rejections_and_storage_failures_skip_gemini(self):
        storage = Mock()
        missing = agent.inspect_postsell_view(self.pairing, "back", storage)
        self.assertEqual(missing.status, "MISSING_POSTSELL")
        storage.assert_not_called()
        with Image.open(INTACT_SHOE) as shoe:
            small = encode(shoe.resize((480, 320)))
            blurred = encode(shoe.filter(ImageFilter.GaussianBlur(6)))
        for data, reason in ((small, "LOW_RESOLUTION"), (blurred, "POSSIBLE_BLUR"), (b"", "INVALID_IMAGE")):
            result = agent.inspect_postsell_view(self.pairing, "right", Mock(return_value=data))
            self.assertEqual((result.status, result.retake_reason), ("RETAKE_REQUIRED", reason))
        for error, code in ((FileNotFoundError, "EVIDENCE_MISSING"), (TimeoutError, "EVIDENCE_UNAVAILABLE")):
            failure = agent.inspect_postsell_view(self.pairing, "right", Mock(side_effect=error))
            self.assertEqual(failure.error_code, code)
        with self.assertRaises(PermissionDenied):
            agent.inspect_postsell_view(self.pairing, "right", Mock(side_effect=PermissionDenied))
        self.client_factory.assert_not_called()

    def test_invalid_calls_never_become_retakes_or_comparisons(self):
        valid = self.answer
        for function, changes in (
            ("request_view", {}), ("approve_deal", {}), (None, {"defects": []}),
            (None, {"item_visible": False}), (None, {"evidence_sufficient": True}),
            (None, {"regions": assessments(SIDE[:-1])}), (None, {"regions": assessments(SOLE)}),
            (None, {"regions": assessments(("TOE", "HEEL", "MIDSOLE", "TOE"))}),
        ):
            with self.subTest(function=function, changes=changes):
                self.function_name = function
                self.answer = valid | changes
                self.assertEqual(self.check_view(self.photo).error_code, "INVALID_PROVIDER_RESPONSE")

    def test_provider_failure_preserves_retry_hint_without_retrying_inline(self):
        for self.code, delay in ((0, None), (429, 30)):
            self.retry_after = "30"
            failure = self.check_view(self.photo)
            self.assertEqual(failure, schemas.InspectionFailure(error_code="PROVIDER_UNAVAILABLE", retry_after=delay))
