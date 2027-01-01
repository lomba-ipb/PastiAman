import json
from base64 import b64decode
from dataclasses import replace
from unittest.mock import Mock, call, patch

from django.core.exceptions import PermissionDenied

from integrations import gemini

from . import agent, schemas, tools
from .test_agent import ANGLES, SCRATCH, guided, view
from .test_gemini import SIDE, MockGeminiTestCase, assessments
from .test_quality import DAMAGED_SHOE, INTACT_SHOE


class ComparisonExecutionTests(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        scope = dict(deal_id="deal", revision_id="r2")
        photos = tuple(map(guided, ANGLES))
        scratch = schemas.SummaryFinding(**guided("right").model_dump(), **SCRATCH.model_dump())
        self.access = schemas.ComparisonAccess(
            actor_id="buyer",
            deal=schemas.ComparisonDeal(deal_id="deal", locked_revision_id="r2", buyer_id="buyer", seller_id="seller"),
            revision=schemas.ComparisonRevision(**scope, locked=True, category="shoes", photos=photos,
                                                known_defects=(scratch,)),
            approvals=tuple(schemas.RevisionApproval(**scope, user_id=user, approved=True)
                            for user in ("buyer", "seller")),
            presell=tuple(schemas.ComparisonEvidence(**scope, **p.model_dump(), stage="PRESELL", uploader_id="seller")
                          for p in photos),
            postsell=(schemas.ComparisonEvidence(**scope, evidence_id="delivery-right", kind="GUIDED",
                                                 angle="right", stage="POSTSELL", uploader_id="buyer"),),
        )
        self.before, self.after = INTACT_SHOE.read_bytes(), DAMAGED_SHOE.read_bytes()
        pairing = tools.pair_postsell_photos(
            deal=self.access.deal, revision=self.access.revision, approvals=self.access.approvals,
            presell=self.access.presell, postsell=self.access.postsell,
        )
        baseline = schemas.PresellProgress(**scope, photos=photos, results={"photo-right": view("right")})
        report = dict(item_visible=True, observed_angle="right", regions=assessments(SIDE))
        with patch.object(gemini, "request_image_function", return_value=("record_view_observations", report)):
            self.decision = agent.inspect_postsell_pair(pairing, "right", baseline, lambda key: self.after)
            self.missing = agent.inspect_postsell_pair(pairing, "sole", baseline, lambda key: None)
        self.authorize = Mock(return_value=self.access)
        self.storage = Mock(side_effect=[self.before, self.after])
        self.function_name = "record_comparison_observations"
        self.answer = {"observations": [dict(region=r, observation="NO_VISIBLE_CHANGE") for r in SIDE]}

    def execute(self):
        return agent.execute_postsell_comparison(
            self.decision, authorize=self.authorize, load_original=self.storage,
        )

    def test_buyer_compares_only_the_selected_originals_once_without_repeating_coverage(self):
        original = self.decision.model_dump()
        self.answer["observations"][0].update(observation="APPROVED_DEFECT_VISIBLE", defect_type="SCRATCH",
                                               known_defect_index=0)
        self.answer["observations"][3].update(observation="DEFECT_ONLY_ON_DELIVERY", defect_type="SEPARATION")
        result = self.execute()
        self.assertEqual(self.storage.call_args_list, [
            call(self.access, "photo-right"), call(self.access, "delivery-right"),
        ])
        request, = self.requests
        content = json.loads(request.content)["input"][0]["content"]
        self.assertEqual([b64decode(p["data"]) for p in content if p["type"] == "image"], [self.before, self.after])
        self.assertEqual([f.classification for f in result.findings], [
            "KNOWN_DEFECT", "UNCHANGED", "UNCHANGED", "POSSIBLE_NEW_DEFECT",
        ])
        self.assertEqual(result.findings[0].known_defect, self.access.revision.known_defects[0])
        self.assertEqual(self.decision.model_dump(), original)

    def test_denied_seller_and_outsider_cannot_read_evidence(self):
        for grant in (None, replace(self.access, actor_id="seller"), replace(self.access, actor_id="outsider")):
            self.authorize.return_value = grant
            with self.assertRaises(PermissionDenied):
                self.execute()
        self.storage.assert_not_called()
        self.client_factory.assert_not_called()

    def test_reject_ineligible_stale_unapproved_or_foreign_inputs_before_storage(self):
        photo, = self.access.postsell
        for grant in (
            replace(self.access, approvals=self.access.approvals[:1]),
            replace(self.access, deal=self.access.deal.model_copy(update={"locked_revision_id": "r3"})),
            replace(self.access, postsell=(photo.model_copy(update={"deal_id": "other"}),)),
            replace(self.access, postsell=(photo.model_copy(update={"evidence_id": "replacement"}),)),
        ):
            self.authorize.return_value = grant
            with self.assertRaises(ValueError):
                self.execute()
        self.authorize.return_value = self.access
        self.decision = self.missing
        with self.assertRaises(ValueError):
            self.execute()
        self.storage.assert_not_called()
        self.client_factory.assert_not_called()

    def test_revoked_access_or_changed_approval_stops_at_the_next_boundary(self):
        for reads, changed in ((1, None), (2, replace(self.access, approvals=()))):
            with self.subTest(reads=reads):
                self.authorize.side_effect = [self.access] * reads + [changed]
                self.storage.reset_mock()
                self.storage.side_effect = [self.before, self.after]
                with self.assertRaises(PermissionDenied):
                    self.execute()
                self.assertEqual(self.storage.call_count, reads)
        self.client_factory.assert_not_called()

    def test_replacement_cannot_reuse_the_previous_delivery_check(self):
        photo, = self.access.postsell
        replacement = photo.model_copy(update={"evidence_id": "replacement"})
        self.authorize.return_value = replace(self.access, postsell=(replacement,))
        pair = self.decision.pair.model_copy(update={"postsell_id": "replacement"})
        self.decision = self.decision.model_copy(update={"pair": pair})
        with self.assertRaises(ValueError):
            self.execute()
        self.storage.assert_not_called()
        self.client_factory.assert_not_called()

    def test_revoke_during_provider_request_discards_findings(self):
        self.authorize.side_effect = lambda: None if self.requests else self.access
        with self.assertRaises(PermissionDenied):
            self.execute()
        self.assertEqual(len(self.requests), 1)

    def test_storage_failures_on_either_original_stop_without_gemini(self):
        for first in ([], [self.before]):
            for error, code in ((FileNotFoundError, "EVIDENCE_MISSING"), (TimeoutError, "EVIDENCE_UNAVAILABLE")):
                with self.subTest(read=len(first) + 1, error=error):
                    self.storage.reset_mock()
                    self.storage.side_effect = [*first, error("private object path")]
                    self.assertEqual(self.execute(), schemas.InspectionFailure(error_code=code))
                    self.assertEqual(self.storage.call_count, len(first) + 1)
            self.storage.side_effect = [*first, PermissionError("private object path")]
            with self.assertRaises(PermissionDenied):
                self.execute()
        self.client_factory.assert_not_called()

    def test_corrupt_original_is_an_evidence_failure_without_findings(self):
        for data in ([b"broken", self.after], [self.before, b"broken"]):
            self.storage.side_effect = data
            self.assertEqual(self.execute().error_code, "EVIDENCE_INVALID")
        self.client_factory.assert_not_called()

    def test_provider_errors_are_sanitized_without_retrying_or_reading_again(self):
        self.retry_after = "30"
        self.answer = {"observations": []}
        for status, code, delay in (
            (0, "PROVIDER_UNAVAILABLE", None), (429, "PROVIDER_UNAVAILABLE", 30),
            (403, "PROVIDER_CONFIGURATION", None), (200, "INVALID_PROVIDER_RESPONSE", None),
        ):
            with self.subTest(status=status):
                self.code = status
                self.requests.clear()
                self.storage.reset_mock()
                self.storage.side_effect = [self.before, self.after]
                self.assertEqual(self.execute(), schemas.InspectionFailure(error_code=code, retry_after=delay))
                self.assertEqual(self.storage.call_count, 2)
                self.assertEqual(len(self.requests), 1)
