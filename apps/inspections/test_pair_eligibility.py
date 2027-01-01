from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied

from . import agent, schemas, tools
from .test_agent import ANGLES, SCRATCH, guided, view
from .test_gemini import SIDE, SOLE, assessments
from .test_pairing import PostsellPairingCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE


class PairEligibilityTests(PostsellPairingCase):
    def setUp(self):
        super().setUp()
        self.pairing = self.pair()
        self.baseline = schemas.PresellProgress(
            deal_id="deal", revision_id="r2", photos=self.revision.photos,
            results={"photo-right": view("right", defects=[SCRATCH]), "photo-sole": view("sole")},
        )
        self.storage = Mock(return_value=INTACT_SHOE.read_bytes())
        self.observe = self.enterContext(patch("integrations.gemini.request_image_function"))
        self.observe.return_value = ("record_view_observations", {
            "item_visible": True, "observed_angle": "right", "regions": assessments(SIDE),
        })

    def inspect(self, angle="right"):
        return agent.inspect_postsell_pair(self.pairing, angle, self.baseline, self.storage)

    def test_incomplete_approved_view_blocks_even_a_clear_delivery(self):
        for result in (view("right", "INCOMPLETE_VIEW"), view("right", "POSSIBLE_BLUR"),
                       schemas.PhotoRejection(retake_reason="LOW_RESOLUTION"), None):
            with self.subTest(result=result):
                results = {"photo-left": view("left")}
                if result is not None:
                    results["photo-right"] = result
                self.baseline = self.baseline.model_copy(update={"results": results})
                original = self.baseline.model_dump()
                decision = self.inspect()
                self.assertEqual(decision.status, "INSUFFICIENT_BASELINE")
                self.assertEqual(decision.pair.presell_id, "photo-right")
                self.assertEqual(decision.baseline.evidence_id, "photo-right")
                self.assertEqual(decision.baseline.status, "RETAKE_REQUIRED" if result else "PENDING")
                self.assertIsNone(decision.delivery)
                self.assertEqual(self.baseline.model_dump(), original)
        self.storage.assert_not_called()
        self.observe.assert_not_called()

    def test_matching_coverage_allows_both_generated_shoes_without_classifying_damage(self):
        for path in (INTACT_SHOE, DAMAGED_SHOE):
            with self.subTest(path=path.name):
                self.storage.reset_mock()
                self.observe.reset_mock()
                self.storage.return_value = path.read_bytes()
                decision = self.inspect()
                self.assertEqual(decision.status, "COMPARABLE")
                self.assertEqual((decision.deal_id, decision.revision_id), ("deal", "r2"))
                self.assertEqual(decision.pair, self.pairing.pairs[3])
                self.assertEqual(decision.delivery.status, "READY_FOR_COMPARISON")
                self.assertEqual(decision.known_defects, self.revision.known_defects)
                self.storage.assert_called_once_with("delivery-right")
                self.assertEqual(self.observe.call_count, 1)
                self.assertEqual(self.observe.call_args.args[0], path.read_bytes())

    def test_pair_decision_rejects_unrelated_or_unfinished_checks(self):
        decision = self.inspect()
        local = tools.check_postsell_quality(self.pairing, "right", self.storage)
        data = dict(decision)
        self.assertEqual(schemas.PairEligibility.model_validate(data), decision)
        with self.assertRaises(ValueError):
            schemas.PairEligibility.model_validate(data | {"delivery": local})
        for field, update in (
            ("baseline", {"evidence_id": "photo-left"}), ("baseline", {"status": "PENDING"}),
            ("pair", {"postsell_id": "other"}),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                schemas.PairEligibility.model_validate(data | {field: dict(data[field]) | update})

    def test_missing_delivery_needs_no_observation_or_storage_read(self):
        self.pairing = self.pair(postsell=())
        decision = self.inspect("front")
        self.assertEqual(decision.status, "MISSING_POSTSELL")
        self.assertEqual(decision.pair.presell_id, "photo-front")
        self.storage.assert_not_called()
        self.observe.assert_not_called()

    def test_right_retake_keeps_the_approved_scratch_on_the_seller_original(self):
        original = self.pairing.model_dump()
        self.observe.return_value = ("request_view", {
            "item_visible": True, "observed_angle": "right", "regions": assessments(SIDE, HEEL="MISSING"),
        })
        decision = self.inspect()
        self.assertEqual(decision.status, "POSTSELL_RETAKE_REQUIRED")
        self.assertEqual(decision.delivery.retake_reason, "INCOMPLETE_VIEW")
        finding, = decision.known_defects
        self.assertEqual((finding.type, finding.evidence_id), ("SCRATCH", "photo-right"))
        self.assertEqual(self.pairing.model_dump(), original)

    def test_partial_delivery_sole_requires_a_retake(self):
        self.observe.return_value = ("record_view_observations", {
            "item_visible": True, "observed_angle": "sole", "regions": assessments(SOLE, HEEL_TREAD="PARTIAL"),
        })
        decision = self.inspect("sole")
        self.assertEqual(decision.status, "POSTSELL_RETAKE_REQUIRED")
        self.assertEqual(decision.delivery.retake_reason, "INCOMPLETE_VIEW")

    def test_unreadable_delivery_is_a_local_retake(self):
        self.storage.return_value = b""
        decision = self.inspect()
        self.assertEqual(decision.status, "POSTSELL_RETAKE_REQUIRED")
        self.assertEqual(decision.delivery.retake_reason, "INVALID_IMAGE")
        self.observe.assert_not_called()

    def test_invalid_scope_and_contradictory_accepted_observations_fail_before_io(self):
        swapped = tuple(guided(a).model_copy(update={"evidence_id": f"photo-{b}"})
                        for a, b in zip(ANGLES, reversed(ANGLES)))
        for changes in (
            {"deal_id": "other"}, {"revision_id": "r1"}, {"photos": swapped},
            {"photos": self.revision.photos[:-1]}, {"retired_ids": frozenset({"photo-right"})},
            {"results": {"delivery-right": view("right")}}, {"results": {"photo-right": view("left")}},
            {"results": {"photo-right": view("right").model_copy(update={"regions": view("sole").regions})}},
            {"results": {"photo-right": view("right").model_copy(update={"function_name": "request_view"})}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                agent.inspect_postsell_pair(self.pairing, "right", self.baseline.model_copy(update=changes), self.storage)
        self.storage.assert_not_called()
        self.observe.assert_not_called()

    def test_storage_provider_and_baseline_failures_stay_separate_from_decisions(self):
        self.storage.side_effect = PermissionDenied
        with self.assertRaises(PermissionDenied):
            self.inspect()
        self.storage.side_effect = TimeoutError
        self.assertEqual(self.inspect().error_code, "EVIDENCE_UNAVAILABLE")
        self.storage.side_effect = None
        self.observe.return_value = ("record_view_observations", {})
        self.assertEqual(self.inspect().error_code, "INVALID_PROVIDER_RESPONSE")
        failure = schemas.InspectionFailure(error_code="PROVIDER_UNAVAILABLE", retry_after=30)
        self.baseline = self.baseline.model_copy(update={"results": {"photo-right": failure}})
        self.storage.reset_mock()
        self.assertEqual(self.inspect(), failure)
        self.storage.assert_not_called()
