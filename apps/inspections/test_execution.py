from unittest.mock import Mock, call

from django.core.exceptions import PermissionDenied
from django.utils.timezone import is_aware
from PIL import Image, ImageFilter

from integrations.gemini import GeminiUnavailable

from .agent import execute_presell_step
from .quality import MAX_FILE_BYTES
from .schemas import DefectCloseupReport, ShoeViewReport
from .test_agent import ANGLES, DETAIL, SCRATCH, closeup, guided, view
from .test_gemini import MockGeminiTestCase
from .test_quality import INTACT_SHOE, encode


class PresellExecutionTests(MockGeminiTestCase):
    def test_resume_one_photo_at_a_time_until_waiting_for_evidence(self):
        with Image.open(INTACT_SHOE) as image:
            blurred = encode(image.filter(ImageFilter.GaussianBlur(6)))
        photos = [DETAIL, *map(guided, reversed(ANGLES[:-1]))]
        load = Mock(side_effect=lambda key: blurred if key == "photo-top" else self.photo)
        results = {}
        for index, angle in enumerate(ANGLES[:-1], start=1):
            defects = [SCRATCH] if angle in ("right", "top") else []
            self.answer = view(angle, defects=defects).model_dump(include=set(ShoeViewReport.model_fields))
            run = execute_presell_step("shoes", iter(photos), results, load)
            self.assertEqual(len(results), index - 1)
            self.assertEqual(len(run.results), index)
            self.assertEqual((load.call_count, len(self.requests)), (index, index))
            self.assertEqual(load.call_args, call(f"photo-{angle}"))
            step = run.step
            self.assertEqual((step.action, step.tool), ("INSPECT_VIEW", "inspect_photo_view"))
            self.assertEqual((step.evidence_id, step.angle), (f"photo-{angle}", angle))
            self.assertTrue(is_aware(step.started_at))
            self.assertGreaterEqual(step.duration_ms, 0)
            self.assertEqual(step.defect_count, 1 if angle == "right" else 0)
            if angle == "top":
                self.assertEqual((step.outcome, step.retake_reason), ("RETAKE_REQUIRED", "POSSIBLE_BLUR"))
            else:
                self.assertEqual(step.outcome, "SUCCEEDED")
            results = run.results

        self.answer = closeup().model_dump(include=set(DefectCloseupReport.model_fields))
        self.answer["defects"][0]["type"] = "SEPARATION"
        run = execute_presell_step("shoes", photos, results, load)
        self.assertEqual(load.call_args, call("detail"))
        self.assertEqual((run.step.action, run.step.tool), ("INSPECT_CLOSEUP", "inspect_defect_closeup"))
        self.assertIsNone(run.step.angle)
        self.assertEqual(run.step.defect_count, 1)
        self.assertEqual(run.plan.defects_by_evidence["detail"][0].type, "SEPARATION")
        self.assertEqual((run.plan.sufficient_views, run.plan.defect_count), (4, 2))
        self.assertEqual(run.plan.missing_angles, ("sole",))
        self.assertEqual(run.plan.retakes[0].reason, "POSSIBLE_BLUR")
        self.assertEqual((run.plan.status, run.plan.target_angle), ("NEEDS_EVIDENCE", "top"))
        waiting = execute_presell_step("shoes", photos, run.results, load)
        self.assertIsNone(waiting.step)
        self.assertEqual(waiting.plan, run.plan)
        self.assertEqual((load.call_count, len(self.requests)), (6, 6))

    def test_review_ready_and_previous_provider_failure_do_no_work(self):
        photos = list(map(guided, ANGLES))
        results = {p.evidence_id: view(p.angle) for p in photos}
        load = Mock()
        ready = execute_presell_step("shoes", photos, results, load)
        self.assertIsNone(ready.step)
        self.assertEqual(ready.plan.status, "READY_FOR_REVIEW")
        results["photo-top"] = GeminiUnavailable("private details")
        failed = execute_presell_step("shoes", photos, results, load)
        self.assertIsNone(failed.step)
        self.assertEqual(failed.plan.status, "FAILED")
        self.assertNotIn("private details", failed.model_dump_json())
        load.assert_not_called()
        self.assertFalse(self.requests)

    def test_reject_invalid_references_before_loading(self):
        load = Mock()
        with self.assertRaises(ValueError):
            execute_presell_step("shoes", [DETAIL, DETAIL], {}, load)
        with self.assertRaises(ValueError):
            execute_presell_step("shoes", [DETAIL], {"foreign": closeup()}, load)
        load.assert_not_called()

    def test_denied_access_stops_before_inspection(self):
        for error in (PermissionDenied, PermissionError):
            with self.assertRaises(PermissionDenied) as denied:
                execute_presell_step("shoes", [DETAIL], {}, Mock(side_effect=error("private")))
            self.assertNotIn("private", str(denied.exception))
        self.assertFalse(self.requests)

    def test_missing_storage_pauses_without_requesting_a_retake(self):
        for load, code in (
            (Mock(side_effect=OSError("private signed URL")), "EVIDENCE_UNAVAILABLE"),
            ({}.__getitem__, "EVIDENCE_MISSING"), (Mock(return_value=None), "EVIDENCE_MISSING"),
        ):
            with self.subTest(code=code):
                run = execute_presell_step("shoes", [DETAIL], {}, load)
                self.assertEqual((run.step.tool, run.step.outcome), ("load_image", "FAILED"))
                self.assertEqual(run.step.error_code, code)
                self.assertEqual(run.plan.failed_evidence_ids, ("detail",))
                self.assertFalse(run.plan.retakes)
                self.assertNotIn("private", run.model_dump_json())
        self.assertFalse(self.requests)

    def test_local_quality_rejections_skip_gemini(self):
        for data, reason in (
            (b"invalid", "INVALID_IMAGE"),
            (bytes(MAX_FILE_BYTES + 1), "IMAGE_TOO_LARGE"),
            (encode(Image.new("RGB", (320, 240))), "LOW_RESOLUTION"),
        ):
            with self.subTest(reason=reason):
                run = execute_presell_step("shoes", [guided("front")], {}, Mock(return_value=data))
                self.assertEqual((run.step.outcome, run.step.retake_reason), ("RETAKE_REQUIRED", reason))
                self.assertEqual(run.plan.retakes[0].reason, reason)
                self.assertEqual(run.plan.next_action, "REQUEST_VIEW")
        self.assertFalse(self.requests)

    def test_provider_failures_preserve_progress_and_never_auto_retry(self):
        photos = [guided("front"), guided("sole"), DETAIL]
        previous = {"photo-front": view("front")}
        self.answer = "invalid JSON with private details"
        for code, error in (
            (0, "PROVIDER_UNAVAILABLE"), (429, "PROVIDER_UNAVAILABLE"),
            (503, "PROVIDER_UNAVAILABLE"), (401, "PROVIDER_CONFIGURATION"),
            (200, "INVALID_PROVIDER_RESPONSE"),
        ):
            with self.subTest(code=code):
                self.code = code
                self.requests.clear()
                load = Mock(return_value=self.photo)
                run = execute_presell_step("shoes", photos, previous, load)
                self.assertEqual((run.step.outcome, run.step.error_code), ("FAILED", error))
                self.assertEqual(run.results["photo-front"], previous["photo-front"])
                self.assertEqual(run.plan.failed_evidence_ids, ("photo-sole",))
                self.assertNotIn("private", run.model_dump_json())
                stopped = execute_presell_step("shoes", photos, run.results, load)
                self.assertIsNone(stopped.step)
                self.assertEqual(stopped.plan.status, "FAILED")
                load.assert_called_once_with("photo-sole")
                self.assertEqual(len(self.requests), 1)
