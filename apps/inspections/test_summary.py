import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from .agent import build_presell_summary, resume_presell_inspection, update_presell_evidence
from .schemas import InspectionFailure, PhotoRejection, PresellProgress
from .test_agent import ANGLES, DETAIL, SCRATCH, closeup, guided, view


def checkpoint(photos=(), results=None):
    return PresellProgress(deal_id="deal", revision_id="r1", photos=tuple(photos), results=results or {})


class PresellSummaryTests(SimpleTestCase):
    def test_empty_inspection_lists_all_missing_views_in_capture_order(self):
        summary = build_presell_summary(checkpoint())
        self.assertEqual((summary.status, summary.ready_for_review), ("NEEDS_EVIDENCE", False))
        self.assertEqual((summary.sufficient_views, summary.required_views), (0, 6))
        self.assertEqual(summary.missing_angles, ANGLES)
        self.assertEqual(tuple(v.angle for v in summary.views), ANGLES)
        self.assertTrue(all(v.status == "MISSING" and v.evidence_id is None for v in summary.views))
        self.assertEqual(summary.finding_count, 0)

    def test_pending_missing_and_retake_views_are_distinct(self):
        photos = [guided(a) for a in reversed(ANGLES[:-1])]
        self.assertEqual(build_presell_summary(checkpoint(photos)).status, "PENDING")
        results = {f"photo-{a}": view(a) for a in ANGLES[:3]}
        results["photo-right"] = view("right", "INCOMPLETE_VIEW")
        summary = build_presell_summary(checkpoint(photos, results))
        self.assertEqual((summary.status, summary.sufficient_views), ("IN_PROGRESS", 3))
        self.assertEqual([v.status for v in summary.views], ["SUFFICIENT"] * 3 + [
            "RETAKE_REQUIRED", "PENDING", "MISSING",
        ])
        self.assertEqual(summary.missing_angles, ("sole",))
        self.assertEqual(summary.views[3].partial_regions, ("TOE",))
        self.assertEqual(summary.views[3].retake_reason, "INCOMPLETE_VIEW")
        self.assertEqual(summary.views[4].evidence_id, "photo-top")

    def test_closeup_and_repeated_observations_keep_their_sources_and_visibility(self):
        tear = SCRATCH.model_copy(update={"type": "TEAR", "visibility": "CLEAR"})
        progress = checkpoint([DETAIL, guided("right")], {
            "detail": closeup(), "photo-right": view("right", defects=[SCRATCH, tear]),
        })
        before = progress.model_dump_json()
        with patch("apps.inspections.agent.execute_presell_step") as execute:
            summary = build_presell_summary(progress)
            self.assertEqual(summary.model_dump_json(), build_presell_summary(progress).model_dump_json())
            execute.assert_not_called()
        self.assertEqual(progress.model_dump_json(), before)
        self.assertEqual(summary.sufficient_views, 1)
        self.assertEqual(summary.views[3].finding_count, 2)
        self.assertEqual(summary.closeups[0].finding_count, 1)
        self.assertEqual([(f.evidence_id, f.angle, f.type) for f in summary.findings], [
            ("photo-right", "right", "SCRATCH"), ("photo-right", "right", "TEAR"), ("detail", None, "SCRATCH"),
        ])
        payload = json.loads(summary.model_dump_json())
        self.assertEqual((payload["deal_id"], payload["revision_id"], payload["category"]), ("deal", "r1", "shoes"))
        self.assertEqual((payload["finding_count"], payload["uncertain_count"]), (3, 2))
        self.assertFalse(payload["ready_for_review"])
        self.assertNotIn("steps", payload)

    def test_optional_retake_and_findings_do_not_block_review(self):
        photos = [*map(guided, ANGLES), DETAIL]
        results = {f"photo-{a}": view(a) for a in ANGLES}
        results["photo-right"] = view("right", defects=[SCRATCH])
        summary = build_presell_summary(checkpoint(photos, results | {"detail": closeup(False)}))
        self.assertTrue(summary.ready_for_review)
        self.assertEqual((summary.sufficient_views, summary.uncertain_count), (6, 1))
        self.assertEqual(summary.retakes[0].evidence_id, "detail")
        self.assertEqual(summary.closeups[0].status, "RETAKE_REQUIRED")
        for rejection in (view("top", "POSSIBLE_BLUR"), PhotoRejection(retake_reason="INVALID_IMAGE")):
            results["photo-top"] = rejection
            blocked = build_presell_summary(checkpoint(photos, results | {"detail": closeup()}))
            self.assertFalse(blocked.ready_for_review)
            self.assertEqual(blocked.views[4].retake_reason, rejection.retake_reason)

    def test_retry_then_exhaustion_never_requests_a_retake(self):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        load = Mock(side_effect=OSError("private storage details"))
        progress = resume_presell_inspection(checkpoint([guided("sole")]), load, now=now)
        pending = build_presell_summary(progress)
        self.assertEqual((pending.status, pending.views[-1].status), ("RETRY_PENDING", "RETRY_PENDING"))
        self.assertEqual(pending.retry.retry_at, now + timedelta(seconds=5))
        self.assertFalse(pending.failures)
        restored = PresellProgress.model_validate_json(progress.model_dump_json())
        with patch("apps.inspections.tools.inspect_photo_view", return_value=view("sole")):
            recovered = resume_presell_inspection(restored, Mock(return_value=b"fixture"), now=pending.retry.retry_at)
        summary = build_presell_summary(recovered)
        self.assertEqual(summary.views[-1].status, "SUFFICIENT")
        self.assertIsNone(summary.retry)
        self.assertFalse(summary.failures)

        for seconds in (5, 25):
            progress = resume_presell_inspection(progress, load, now=now + timedelta(seconds=seconds))
        failed = build_presell_summary(progress)
        self.assertEqual((failed.status, failed.views[-1].status), ("FAILED", "FAILED"))
        self.assertIsNone(failed.retry)
        self.assertFalse(failed.retakes)
        self.assertEqual(failed.failures[0].error_code, "EVIDENCE_UNAVAILABLE")
        self.assertNotIn("private", failed.model_dump_json())
        self.assertEqual(load.call_count, 3)

    def test_replacement_excludes_superseded_findings_and_keeps_old_revision(self):
        old = checkpoint([guided("right"), DETAIL], {
            "detail": closeup(), "photo-right": view("right", defects=[SCRATCH]),
        })
        replacement = guided("right").model_copy(update={"evidence_id": "new"})
        new = update_presell_evidence(
            old, [replacement, DETAIL], deal_id="deal", previous_revision_id="r1", revision_id="r2",
        )
        current = build_presell_summary(new)
        self.assertEqual(current.revision_id, "r2")
        self.assertEqual([f.evidence_id for f in current.findings], ["detail"])
        self.assertNotIn("photo-right", current.model_dump_json())
        self.assertEqual(build_presell_summary(old).finding_count, 2)

    def test_invalid_evidence_and_contradictory_results_are_rejected(self):
        for progress in (
            checkpoint([DETAIL], {"foreign": InspectionFailure(error_code="EVIDENCE_MISSING")}),
            checkpoint([DETAIL], {"detail": view("front")}),
            checkpoint([DETAIL, DETAIL]),
            checkpoint([DETAIL], {"detail": closeup()}).model_copy(update={"retired_ids": frozenset({"detail"})}),
        ):
            with self.assertRaises(ValueError):
                build_presell_summary(progress)
