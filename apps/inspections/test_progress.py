from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, call

from django.core.exceptions import PermissionDenied
from PIL import Image, ImageFilter

from .agent import plan_presell_progress, resume_presell_inspection, update_presell_evidence
from .schemas import DefectCloseupReport, PresellProgress, ShoeViewReport
from .test_agent import ANGLES, DETAIL, SCRATCH, closeup, guided, view
from .test_gemini import MockGeminiTestCase
from .test_quality import INTACT_SHOE, encode


class ProgressTests(MockGeminiTestCase):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 1, 1, tzinfo=UTC)
        self.load = Mock(return_value=self.photo)
        self.initial = PresellProgress(deal_id="deal", revision_id="r1", photos=(guided("sole"),))

    def resume(self, progress, seconds=0):
        self.now += timedelta(seconds=seconds)
        return resume_presell_inspection(progress, self.load, now=self.now)

    def test_transient_failures_wait_and_stop_at_three_attempts(self):
        self.code = 503
        first = self.resume(self.initial)
        self.assertEqual(plan_presell_progress(first).status, "RETRY_PENDING")
        self.assertEqual(first.retry.retry_at, self.now + timedelta(seconds=5))
        self.assertIs(self.resume(first, 4), first)
        self.code = 0
        second = self.resume(first, 1)
        self.assertEqual(second.retry.attempts, 2)
        self.assertEqual(second.retry.retry_at, self.now + timedelta(seconds=20))
        self.assertIs(self.resume(second, 19), second)
        failed = self.resume(second, 1)
        self.assertEqual(plan_presell_progress(failed).status, "FAILED")
        self.assertIsNone(failed.retry)
        self.assertIs(self.resume(failed, 60), failed)
        self.assertEqual((len(failed.steps), self.load.call_count, len(self.requests)), (3, 3, 3))
        self.assertNotIn("private", failed.model_dump_json())

    def test_rate_limit_honors_longer_retry_after_and_restores_progress(self):
        self.code = 429
        self.retry_after = "90"
        pending = self.resume(self.initial)
        restored = PresellProgress.model_validate_json(pending.model_dump_json())
        self.assertEqual(restored, pending)
        self.assertIs(self.resume(restored, 89), restored)
        self.code = 200
        done = self.resume(restored, 1)
        self.assertEqual([s.outcome for s in done.steps], ["FAILED", "SUCCEEDED"])
        self.assertEqual(done.steps[-1].started_at, self.now)
        self.assertIsNone(done.retry)
        self.assertEqual(len(self.requests), 2)

    def test_invalid_output_gets_one_retry_and_configuration_gets_none(self):
        self.answer = "bad json"
        failed = self.resume(self.resume(self.initial), 5)
        self.assertIs(self.resume(failed, 60), failed)
        self.code = 401
        permanent = self.resume(self.initial)
        self.assertIs(self.resume(permanent, 60), permanent)
        self.assertEqual(len(self.requests), 3)

    def test_retry_after_date_and_invalid_header(self):
        self.code = 503
        for header, delay in (("Thu, 01 Jan 2026 00:01:00 GMT", 60), ("invalid", 5), ("1", 5)):
            self.retry_after = header
            pending = self.resume(self.initial)
            self.assertEqual(pending.retry.retry_at, self.now + timedelta(seconds=delay))

    def test_restored_retry_must_agree_with_failure_and_history(self):
        self.code = 503
        pending = self.resume(self.initial)
        for change in ({"attempts": 2}, {"error_code": "EVIDENCE_MISSING"}, {"retry_at": self.now}):
            retry = pending.retry.model_copy(update=change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.resume(pending.model_copy(update={"retry": retry}), 60)
        self.load.assert_called_once_with("photo-sole")

    def test_storage_outage_can_recover_but_missing_and_denied_stop(self):
        self.load.side_effect = [KeyError(), FileNotFoundError(), PermissionError(), OSError(), self.photo]
        for _ in range(2):
            missing = self.resume(self.initial)
            self.assertIs(self.resume(missing, 60), missing)
        with self.assertRaises(PermissionDenied):
            self.resume(self.initial)
        pending = self.resume(self.initial)
        self.assertEqual(pending.retry.attempts, 1)
        self.assertFalse(self.requests)
        done = self.resume(pending, 5)
        self.assertEqual(plan_presell_progress(done).sufficient_views, 1)
        self.assertEqual(len(self.requests), 1)

    def revise(self, progress, photos, revision="r2"):
        return update_presell_evidence(
            progress, photos, deal_id="deal", previous_revision_id=progress.revision_id, revision_id=revision,
        )

    def test_interrupted_inspection_retries_only_sole_then_replaces_blurry_top(self):
        with Image.open(INTACT_SHOE) as image:
            blurred = encode(image.filter(ImageFilter.GaussianBlur(6)))
        self.load.side_effect = lambda key: blurred if key == "photo-top" else self.photo
        photos = list(map(guided, ANGLES))
        progress = PresellProgress(deal_id="deal", revision_id="r1", photos=tuple(photos))
        for angle in ANGLES:
            defects = [SCRATCH] if angle == "right" else []
            self.answer = view(angle, defects=defects).model_dump(include=set(ShoeViewReport.model_fields))
            self.code = 503 if angle == "sole" else 200
            progress = self.resume(progress)
        self.assertEqual(plan_presell_progress(progress).sufficient_views, 4)
        self.code = 200
        restored = PresellProgress.model_validate_json(progress.model_dump_json())
        waiting = self.resume(restored, 5)
        self.assertEqual(plan_presell_progress(waiting).retakes[0].reason, "POSSIBLE_BLUR")
        self.assertIs(self.resume(waiting, 60), waiting)
        photos[4] = guided("top").model_copy(update={"evidence_id": "new-top"})
        self.answer = view("top").model_dump(include=set(ShoeViewReport.model_fields))
        done = self.resume(self.revise(waiting, photos))
        plan = plan_presell_progress(done)
        self.assertEqual((plan.status, plan.sufficient_views, plan.defect_count), ("READY_FOR_REVIEW", 6, 1))
        self.assertIs(self.resume(done), done)
        expected = [call(f"photo-{a}") for a in ANGLES] + [call("photo-sole"), call("new-top")]
        self.assertEqual(self.load.call_args_list, expected)
        self.assertEqual((len(done.steps), len(self.requests)), (8, 8))
        self.assertIn("photo-top", waiting.results)
        self.assertNotIn("photo-top", done.results)

    def test_replacement_retires_closeup_finding_and_preserves_steps(self):
        self.answer = closeup().model_dump(include=set(DefectCloseupReport.model_fields))
        front = guided("front")
        old = self.resume(PresellProgress(
            deal_id="deal", revision_id="r1", photos=(front, DETAIL), results={"photo-front": view("front")},
        ))
        new = DETAIL.model_copy(update={"evidence_id": "replacement"})
        revised = self.revise(old, [front, guided("sole"), new])
        self.assertEqual(plan_presell_progress(old).defect_count, 1)
        self.assertEqual(plan_presell_progress(revised).defect_count, 0)
        self.assertEqual(revised.steps, old.steps)
        self.assertEqual(plan_presell_progress(revised).target_angle, "sole")
        self.answer = view("sole").model_dump(include=set(ShoeViewReport.model_fields))
        added = self.resume(revised)
        self.assertEqual(plan_presell_progress(added).sufficient_views, 2)
        self.assertEqual(self.load.call_args_list, [call("detail"), call("photo-sole")])
        with self.assertRaises(ValueError):
            self.revise(revised, [DETAIL], "r3")

    def test_added_view_does_not_redirect_retry_and_replaced_failure_clears_it(self):
        self.code = 503
        pending = self.resume(self.initial)
        revised = self.revise(pending, [guided("front"), guided("sole")])
        self.assertIs(self.resume(revised, 4), revised)
        self.code = 200
        done = self.resume(revised, 1)
        self.assertEqual(self.load.call_args_list, [call("photo-sole")] * 2)
        self.assertEqual(plan_presell_progress(done).target_angle, "front")
        replaced = self.revise(pending, [guided("sole").model_copy(update={"evidence_id": "new"})])
        self.assertIsNone(replaced.retry)
        self.assertEqual(plan_presell_progress(replaced).status, "PENDING")

    def test_reject_foreign_stale_and_inconsistent_transitions(self):
        for deal, previous, revision in (("other", "r1", "r2"), ("deal", "r0", "r2"), ("deal", "r1", "r1")):
            with self.assertRaises(ValueError):
                update_presell_evidence(
                    self.initial, [DETAIL], deal_id=deal, previous_revision_id=previous, revision_id=revision,
                )
        with self.assertRaises(ValueError):
            self.revise(self.initial, [DETAIL.model_copy(update={"evidence_id": "photo-sole"})])
        with self.assertRaises(ValueError):
            self.revise(self.initial, [DETAIL, DETAIL])
        self.load.assert_not_called()
