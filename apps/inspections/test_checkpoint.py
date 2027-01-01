import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from integrations.gemini import GeminiUnavailable

from . import agent
from .test_agent import ANGLES, DETAIL, SCRATCH, closeup, guided, view
from .test_summary import checkpoint


class CheckpointTests(SimpleTestCase):
    now = datetime(2026, 1, 1, 12, 30, 0, 123456, tzinfo=UTC)

    def setUp(self):
        self.initial = checkpoint([guided("right")])
        self.load = Mock(return_value=b"private image")

    def advance(self, progress, result, now=None):
        with patch("apps.inspections.tools.inspect_photo_view", side_effect=[result]):
            return agent.resume_presell_inspection(progress, self.load, now=now or self.now)

    def round_trip(self, progress):
        data = agent.serialize_checkpoint(progress)
        self.assertEqual(data["schema_version"], 1)
        restored = agent.restore_checkpoint(json.loads(json.dumps(data)))
        self.assertEqual(restored, progress)
        return restored

    def test_json_round_trip_preserves_review_and_findings(self):
        progress = self.round_trip(checkpoint(map(guided, ANGLES)))
        for angle in ANGLES:
            progress = self.advance(progress, view(angle, defects=[SCRATCH] if angle == "right" else []))
        restored = self.round_trip(progress)
        summary = agent.build_presell_summary(restored)
        self.assertTrue(summary.ready_for_review)
        self.assertEqual(summary.findings[0].evidence_id, "photo-right")

    def test_requires_explicit_supported_integer_version(self):
        data = agent.serialize_checkpoint(self.initial)
        del data["schema_version"]
        with self.assertRaises(ValueError):
            agent.restore_checkpoint(data)
        for version in (2, "1", True, 1.0):
            with self.subTest(version=version), self.assertRaises(ValueError):
                agent.restore_checkpoint(data | {"schema_version": version})

    def test_rejects_unknown_retired_and_inconsistent_evidence(self):
        done = self.advance(self.initial, view("right"))
        for change in ({"retired_ids": ["photo-right"]}, {"results": {}}, {"photos": []}):
            data = agent.serialize_checkpoint(done)
            data["progress"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                agent.restore_checkpoint(data)
        for change in ({"evidence_id": "foreign"}, {"angle": "left"}, {"outcome": "FAILED"},
                       {"defect_count": 1}, {"tool": "load_image"}, {"function_name": "request_view"}):
            data = agent.serialize_checkpoint(done)
            data["progress"]["steps"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                agent.restore_checkpoint(data)

    def test_recovery_preserves_retry_deadline_and_rejects_corrupt_schedule(self):
        deadline = self.now + timedelta(seconds=90)
        pending = self.round_trip(self.advance(self.initial, GeminiUnavailable("private response", deadline)))
        self.assertEqual(pending.retry.retry_at, deadline)
        data = agent.serialize_checkpoint(pending)
        data["progress"]["retry"]["retry_at"] = self.now.isoformat()
        with self.assertRaises(ValueError):
            agent.restore_checkpoint(data)
        data["progress"]["retry"] = None
        with self.assertRaises(ValueError):
            agent.restore_checkpoint(data)

    def test_failure_and_recovery_are_separate_records_and_waiting_adds_none(self):
        pending = self.advance(self.initial, GeminiUnavailable("private response", 90))
        failed = agent.build_execution_record(self.initial, pending)
        self.assertEqual((failed.sequence, failed.result.error_code), (1, "PROVIDER_UNAVAILABLE"))
        self.assertEqual(failed.result.retry_after, 90)
        early = agent.resume_presell_inspection(pending, self.load, now=self.now)
        self.assertIsNone(agent.build_execution_record(pending, early))
        result = view("right").model_copy(update={"function_name": "record_view_observations"})
        done = self.advance(pending, result, pending.retry.retry_at)
        record = agent.build_execution_record(pending, done)
        self.assertEqual((record.schema_version, record.sequence, record.result), (1, 2, result))
        self.assertEqual(record.step.function_name, "record_view_observations")
        self.assertIsNone(agent.build_execution_record(done, self.round_trip(done)))
        self.assertNotIn("private", failed.model_dump_json() + json.dumps(agent.serialize_checkpoint(pending)))
        premature = done.steps[-1].model_copy(update={"started_at": self.now})
        with self.assertRaises(ValueError):
            agent.build_execution_record(pending, done.model_copy(update={"steps": (*pending.steps, premature)}))

    def test_exhausted_retries_restore_but_duplicate_successes_do_not(self):
        progress = self.initial
        for seconds in (0, 5, 25):
            progress = self.advance(progress, GeminiUnavailable("timeout"), self.now + timedelta(seconds=seconds))
        self.assertEqual(agent.plan_presell_progress(self.round_trip(progress)).status, "FAILED")
        done = self.advance(self.initial, view("right"))
        data = agent.serialize_checkpoint(done)
        data["progress"]["steps"] *= 2
        with self.assertRaises(ValueError):
            agent.restore_checkpoint(data)
        retired = agent.update_presell_evidence(done, [], deal_id="deal", previous_revision_id="r1", revision_id="r2")
        with self.assertRaises(ValueError):
            agent.build_execution_record(self.initial, retired)

    def test_storage_outage_and_retake_keep_distinct_tools_and_reasons(self):
        load = Mock(side_effect=OSError("private signed URL"))
        pending = agent.resume_presell_inspection(self.initial, load, now=self.now)
        failed = agent.build_execution_record(self.initial, pending)
        self.assertEqual((failed.step.tool, failed.result.error_code), ("load_image", "EVIDENCE_UNAVAILABLE"))
        self.assertNotIn("private", failed.model_dump_json())
        blurry = self.advance(pending, view("right", "POSSIBLE_BLUR"), pending.retry.retry_at)
        record = agent.build_execution_record(pending, blurry)
        self.assertEqual((record.step.outcome, record.result.retake_reason), ("RETAKE_REQUIRED", "POSSIBLE_BLUR"))

    def test_replacement_preserves_independent_closeup_snapshot(self):
        initial = checkpoint([DETAIL])
        with patch("apps.inspections.tools.inspect_defect_closeup", return_value=closeup()):
            old = agent.resume_presell_inspection(initial, self.load, now=self.now)
        record = agent.build_execution_record(initial, old)
        revised = self.round_trip(agent.update_presell_evidence(
            old, [guided("right")], deal_id="deal", previous_revision_id="r1", revision_id="r2",
        ))
        self.assertFalse(agent.build_presell_summary(revised).findings)
        old.results["detail"].defects.clear()
        self.assertEqual((record.deal_id, record.revision_id, record.step.evidence_id), ("deal", "r1", "detail"))
        self.assertEqual(record.result.defects, [SCRATCH])
        current = agent.build_execution_record(revised, self.advance(revised, view("right")))
        self.assertEqual((current.revision_id, current.sequence), ("r2", 2))

    def test_rejects_skipped_work_rewritten_history_and_unrelated_changes(self):
        initial = checkpoint([guided("right"), guided("sole")])
        first = self.advance(initial, view("right"))
        done = self.advance(first, view("sole"))
        with self.assertRaises(ValueError):
            agent.build_execution_record(initial, done)
        rewritten = first.steps[0].model_copy(update={"duration_ms": 99999})
        altered = view("right").model_copy(update={"observation": "Changed"})
        for change in (
            {"deal_id": "other"}, {"revision_id": "r2"}, {"steps": (rewritten, done.steps[-1])},
            {"results": done.results | {"photo-right": altered}},
            {"results": done.results | {"photo-sole": view("sole", "POSSIBLE_BLUR")}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                agent.build_execution_record(first, done.model_copy(update=change))
        wrong = self.advance(checkpoint([guided("sole")]), view("sole"))
        with self.assertRaises(ValueError):
            agent.build_execution_record(initial, wrong.model_copy(update={"photos": initial.photos}))
