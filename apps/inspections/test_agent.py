from django.test import SimpleTestCase

from apps.evidence.angles import SHOE_REGIONS
from integrations.gemini import GeminiUnavailable

from .agent import plan_presell_inspection
from .schemas import DefectCloseupResult, DefectObservation, InspectionPhoto, VisualInspectionResult

ANGLES = ("front", "back", "left", "right", "top", "sole")
DETAIL = InspectionPhoto(evidence_id="detail", kind="CLOSEUP")
SCRATCH = DefectObservation(
    type="SCRATCH", location="Karet ujung", description="Garis tipis.", visibility="UNCERTAIN",
)


def guided(angle):
    return InspectionPhoto(evidence_id=f"photo-{angle}", kind="GUIDED", angle=angle)


def view(angle, reason=None, defects=()):
    partial = [SHOE_REGIONS[angle][0]] if reason == "INCOMPLETE_VIEW" else []
    return VisualInspectionResult(
        item_visible=True, observed_angle=angle, observation="Tampak sepatu.",
        regions=[{"region": r, "status": "PARTIAL" if r in partial else "VISIBLE"} for r in SHOE_REGIONS[angle]],
        evidence_sufficient=reason is None, retake_reason=reason, defects=list(defects),
        missing_regions=[], partial_regions=partial, unclear_regions=[],
    )


def closeup(clear=True):
    return DefectCloseupResult(
        item_visible=True, detail_clear=clear, observation="Detail ujung sepatu.",
        detail_sufficient=clear, retake_reason=None if clear else "UNCLEAR_VIEW",
        defects=[SCRATCH] if clear else [],
    )


class PresellPlanTests(SimpleTestCase):
    def test_empty_submission_lists_all_views_and_requests_front_first(self):
        plan = plan_presell_inspection("shoes", [], {})
        self.assertEqual(plan.status, "NEEDS_EVIDENCE")
        self.assertEqual(plan.missing_angles, ANGLES)
        self.assertEqual((plan.required_views, plan.sufficient_views), (6, 0))
        self.assertEqual((plan.next_action, plan.target_angle), ("REQUEST_VIEW", "front"))
        self.assertIsNone(plan.target_evidence_id)

    def test_available_guided_photos_precede_closeups_and_missing_requests(self):
        photos = [DETAIL, guided("right"), guided("back")]
        plan = plan_presell_inspection("shoes", photos, {})
        self.assertEqual(plan.status, "PENDING")
        self.assertEqual(plan.next_action, "INSPECT_VIEW")
        self.assertEqual((plan.target_evidence_id, plan.target_angle), ("photo-back", "back"))
        self.assertEqual(plan.missing_angles, ("front", "left", "top", "sole"))
        self.assertEqual(plan.sufficient_views, 0)

    def test_completed_views_are_skipped_and_defects_do_not_block_review(self):
        photos = [guided(a) for a in ANGLES]
        results = {p.evidence_id: view(p.angle) for p in photos[:-1]}
        results["photo-right"] = view("right", defects=[SCRATCH])
        plan = plan_presell_inspection("shoes", photos, results)
        self.assertEqual((plan.status, plan.next_action), ("IN_PROGRESS", "INSPECT_VIEW"))
        self.assertEqual((plan.target_evidence_id, plan.sufficient_views), ("photo-sole", 5))

        results["photo-sole"] = view("sole")
        done = plan_presell_inspection("shoes", photos, results)
        self.assertEqual((done.status, done.next_action), ("READY_FOR_REVIEW", "READY_FOR_REVIEW"))
        self.assertEqual(done.defects_by_evidence, {"photo-right": (SCRATCH,)})
        self.assertEqual(done.sufficient_views, 6)
        self.assertEqual(done, plan_presell_inspection("shoes", photos, results))

    def test_detail_is_inspected_and_retained_while_sole_is_missing(self):
        photos = [guided(a) for a in ANGLES[:-1]]
        results = {p.evidence_id: view(p.angle) for p in photos}
        photos.append(DETAIL)
        plan = plan_presell_inspection("shoes", photos, results)
        self.assertEqual((plan.next_action, plan.target_evidence_id), ("INSPECT_CLOSEUP", "detail"))
        self.assertIsNone(plan.target_angle)

        results["detail"] = closeup()
        plan = plan_presell_inspection("shoes", photos, results)
        self.assertEqual((plan.status, plan.next_action), ("NEEDS_EVIDENCE", "REQUEST_VIEW"))
        self.assertEqual((plan.target_angle, plan.missing_angles), ("sole", ("sole",)))
        self.assertEqual((plan.sufficient_views, plan.defect_count), (5, 1))
        self.assertEqual(plan.defects_by_evidence["detail"], (SCRATCH,))

    def test_retake_targets_the_original_photo_and_keeps_missing_views_separate(self):
        for reason in ("POSSIBLE_BLUR", "INCOMPLETE_VIEW"):
            with self.subTest(reason=reason):
                results = {"photo-front": view("front", reason)}
                plan = plan_presell_inspection("shoes", [guided("front")], results)
                self.assertEqual((plan.next_action, plan.target_angle), ("REQUEST_VIEW", "front"))
                self.assertEqual(plan.target_evidence_id, "photo-front")
                self.assertEqual(plan.retakes[0].reason, reason)
                self.assertEqual(plan.missing_angles, ANGLES[1:])
                self.assertEqual(plan.sufficient_views, 0)

    def test_optional_detail_retake_does_not_block_complete_guided_coverage(self):
        photos = [guided(a) for a in ANGLES]
        results = {p.evidence_id: view(p.angle) for p in photos}
        plan = plan_presell_inspection("shoes", [*photos, DETAIL], results | {"detail": closeup(False)})
        self.assertEqual(plan.status, "READY_FOR_REVIEW")
        self.assertEqual(plan.retakes[0].evidence_id, "detail")

    def test_provider_failure_stops_execution_without_exposing_error_or_requesting_retake(self):
        results = {"photo-back": GeminiUnavailable("sensitive data")}
        plan = plan_presell_inspection("shoes", [guided("front"), guided("back")], results)
        self.assertEqual(plan.status, "FAILED")
        self.assertIsNone(plan.next_action)
        self.assertEqual(plan.failed_evidence_ids, ("photo-back",))
        self.assertEqual(plan.retakes, ())
        self.assertNotIn("sensitive data", plan.model_dump_json())

    def test_results_must_belong_to_the_active_photo_and_match_its_kind_and_view(self):
        for results in (
            {"foreign": view("front")}, {"photo-front": closeup()}, {"detail": view("front")},
            {"photo-front": view("sole")}, {"detail": None},
        ):
            with self.subTest(results=results), self.assertRaises(ValueError):
                plan_presell_inspection("shoes", [guided("front"), DETAIL], results)

    def test_contradictory_results_cannot_count_toward_review(self):
        for result in (
            view("left"),
            view("right").model_copy(update={"missing_regions": ["TOE"]}),
            view("right").model_copy(update={"evidence_sufficient": False}),
            view("right", "POSSIBLE_BLUR", [SCRATCH]),
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                plan_presell_inspection("shoes", [guided("right")], {"photo-right": result})

    def test_invalid_photo_metadata_is_rejected(self):
        for photo_id, kind, angle in (
            (" ", "GUIDED", "top"), ("a", "GUIDED", None), ("a", "GUIDED", "side"),
            ("a", "CLOSEUP", "sole"), ("a", "OTHER", None),
        ):
            with self.subTest(kind=kind, angle=angle), self.assertRaises(ValueError):
                InspectionPhoto(evidence_id=photo_id, kind=kind, angle=angle)

    def test_unsupported_category_duplicate_ids_and_duplicate_views_are_rejected(self):
        front = guided("front")
        for category, photos in (
            ("camera", []),
            ("shoes", [front, InspectionPhoto(evidence_id="photo-front", kind="CLOSEUP")]),
            ("shoes", [front, InspectionPhoto(evidence_id="other", kind="GUIDED", angle="front")]),
        ):
            with self.subTest(photos=photos), self.assertRaises(ValueError):
                plan_presell_inspection(category, photos, {})
