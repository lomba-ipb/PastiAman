from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from integrations.gemini import GeminiUnavailable

from . import agent, tools
from .presentation import build_activity_timeline
from .schemas import ImageQualityResult
from .test_agent import ANGLES, DETAIL, SCRATCH, closeup, guided, view
from .test_summary import checkpoint


class ActivityTimelineTests(SimpleTestCase):
    now = datetime(2026, 1, 1, tzinfo=UTC)

    def attempt(self, before, result, *, detail=False):
        tool = "inspect_defect_closeup" if detail else "inspect_photo_view"
        with patch.object(tools, tool, side_effect=[result]):
            after = agent.resume_presell_inspection(
                before, Mock(return_value=b"private image"), now=before.retry.retry_at if before.retry else self.now,
            )
        return after, agent.build_execution_record(before, after)

    def test_missing_views_never_create_activity(self):
        empty = build_activity_timeline(checkpoint(), [])
        self.assertFalse(empty.entries)
        self.assertIn("tampak depan", empty.next_action)
        partial = checkpoint(map(guided, ANGLES[:-1]), {f"photo-{a}": view(a) for a in ANGLES[:-1]})
        timeline = build_activity_timeline(partial, [])
        self.assertFalse(timeline.entries)
        self.assertEqual((timeline.sufficient_views, timeline.required_views), (5, 6))
        self.assertIn("sol sepatu", timeline.next_action)

    def test_six_ordered_views_preserve_real_metadata_and_leave_review_to_people(self):
        progress = checkpoint(map(guided, ANGLES))
        records = []
        for angle in ANGLES:
            progress, record = self.attempt(progress, view(angle))
            records.append(record)
        timeline = build_activity_timeline(progress, reversed(records))
        self.assertEqual(tuple(entry.angle for entry in timeline.entries), ANGLES)
        self.assertEqual((timeline.status_label, timeline.sufficient_views), ("Siap ditinjau", 6))
        self.assertIn("Tinjau", timeline.next_action)
        last = timeline.entries[-1]
        self.assertEqual((last.sequence, last.started_at, last.duration_ms), (6, self.now, record.step.duration_ms))
        self.assertEqual((last.title, last.status), ("Foto sol sepatu", "Selesai"))
        self.assertIn("pada foto ini", last.description)

    def test_uncertain_and_clear_findings_use_only_controlled_labels(self):
        tear = SCRATCH.model_copy(update={"type": "TEAR", "visibility": "CLEAR", "location": "private path"})
        result = view("right", defects=[SCRATCH, tear, tear]).model_copy(update={
            "observation": "private URL", "function_name": "record_view_observations",
        })
        progress, record = self.attempt(checkpoint([guided("right")]), result)
        timeline = build_activity_timeline(progress, [record])
        entry, = timeline.entries
        self.assertEqual((entry.finding_count, entry.uncertain_count), (3, 1))
        self.assertEqual(entry.status, "Perlu dikonfirmasi")
        self.assertIn("Kemungkinan goresan", entry.description)
        self.assertIn("Indikasi sobekan (2)", entry.description)
        self.assertEqual((entry.evidence_id, entry.function_name), ("photo-right", "record_view_observations"))
        for text in ("private", "photo-right", "record_view_observations", "inspect_photo_view"):
            self.assertNotIn(text, timeline.model_dump_json())

    def test_closeup_findings_and_optional_retakes_do_not_change_required_coverage(self):
        initial = checkpoint([*map(guided, ANGLES), DETAIL], {f"photo-{a}": view(a) for a in ANGLES})
        clear = SCRATCH.model_copy(update={"visibility": "CLEAR"})
        for result, status in ((closeup().model_copy(update={"defects": [clear]}), "Perlu ditinjau"),
                               (closeup(False), "Foto ulang")):
            progress, record = self.attempt(initial, result, detail=True)
            timeline = build_activity_timeline(progress, [record])
            self.assertEqual((timeline.status, timeline.sufficient_views), ("READY_FOR_REVIEW", 6))
            self.assertEqual((timeline.entries[0].title, timeline.entries[0].status), ("Foto detail kerusakan", status))

    def test_retake_guidance_distinguishes_local_rejection_blur_crop_and_angle(self):
        initial = checkpoint([guided("front")])
        for reason, phrase in (
            ("POSSIBLE_BLUR", "buram"), ("WRONG_ANGLE", "sudut"), ("INCOMPLETE_VIEW", "terpotong"),
            ("UNKNOWN_ANGLE", "panduan"), ("ITEM_NOT_VISIBLE", "sepatu"), ("UNCLEAR_VIEW", "pencahayaan"),
            ("LOW_RESOLUTION", "resolusi"), ("IMAGE_TOO_LARGE", "ukuran"), ("INVALID_IMAGE", "JPEG"),
        ):
            local = reason in ("LOW_RESOLUTION", "IMAGE_TOO_LARGE", "INVALID_IMAGE")
            result = tools.PhotoRejected(ImageQualityResult.rejected(reason)) if local else view("front", reason)
            progress, record = self.attempt(initial, result)
            timeline = build_activity_timeline(progress, [record])
            entry, = timeline.entries
            self.assertEqual(entry.status, "Foto ulang")
            self.assertIn(phrase.lower(), entry.description.lower())
            self.assertIn(entry.description, timeline.next_action)
            if local:
                self.assertIsNone(entry.function_name)
                self.assertNotIn("Gemini", timeline.model_dump_json())

    def test_failure_retry_and_recovery_keep_distinct_outcomes(self):
        pending, failed = self.attempt(checkpoint([guided("sole")]), GeminiUnavailable("private error", 90))
        waiting = build_activity_timeline(pending, [failed])
        self.assertEqual(waiting.status_label, "Menunggu percobaan ulang")
        self.assertEqual(waiting.retry_at, self.now + timedelta(seconds=90))
        self.assertNotIn("private", waiting.model_dump_json())
        done, success = self.attempt(pending, view("sole"))
        recovered = build_activity_timeline(done, [success, failed])
        self.assertEqual([e.status for e in recovered.entries], ["Gagal sementara", "Selesai"])
        self.assertIsNone(recovered.retry_at)
        again, second = self.attempt(pending, GeminiUnavailable("private error"))
        stopped, third = self.attempt(again, GeminiUnavailable("private error"))
        terminal = build_activity_timeline(stopped, [failed, second, third])
        self.assertEqual(terminal.entries[-1].status, "Pemeriksaan gagal")
        self.assertIsNone(terminal.retry_at)
        self.assertNotIn("unggah", terminal.next_action.lower())

    def test_missing_file_reports_a_storage_failure_without_retake_or_private_details(self):
        before = checkpoint([guided("sole")])
        after = agent.resume_presell_inspection(before, Mock(side_effect=KeyError("private URL")), now=self.now)
        timeline = build_activity_timeline(after, [agent.build_execution_record(before, after)])
        entry, = timeline.entries
        self.assertEqual((entry.tool, entry.status), ("load_image", "Pemeriksaan gagal"))
        self.assertIn("tidak ditemukan", entry.description)
        self.assertNotIn("private", timeline.model_dump_json())

    def test_replacement_drops_old_findings_and_allows_continuing_sequence(self):
        old, prior = self.attempt(checkpoint([guided("front")]), view("front", defects=[SCRATCH]))
        revised = agent.update_presell_evidence(
            old, [guided("right")], deal_id="deal", previous_revision_id="r1", revision_id="r2",
        )
        current, record = self.attempt(revised, view("right"))
        timeline = build_activity_timeline(current, [record])
        self.assertEqual((timeline.finding_count, timeline.entries[0].sequence), (0, 2))
        with self.assertRaises(ValueError):
            build_activity_timeline(current, [prior, record])

    def test_rejects_duplicate_foreign_or_inconsistent_records(self):
        progress, record = self.attempt(checkpoint([guided("front")]), view("front"))
        with self.assertRaises(ValueError):
            build_activity_timeline(progress, [record, record])
        for change in (
            {"deal_id": "other"}, {"revision_id": "r2"}, {"sequence": 2}, {"result": view("front", "POSSIBLE_BLUR")},
            {"step": record.step.model_copy(update={"evidence_id": "foreign"})},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_activity_timeline(progress, [record.model_copy(update=change)])
