from datetime import timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction

from . import persistence
from .test_agent import view
from .test_persistence import InspectionDatabaseCase


class InspectionModelTests(InspectionDatabaseCase):
    def test_database_rejects_invalid_presell_run_columns(self):
        fields = persistence.run_fields(self.initial)
        for change in ({"stage": "POSTSELL"}, {"status": "APPROVED"}, {"schema_version": 0}):
            with self.subTest(change=change), self.assertRaises(IntegrityError), transaction.atomic():
                self.Run.objects.create(**(fields | change))
        self.assertFalse(self.Run.objects.exists())

    def test_database_rejects_invalid_step_edits_and_preserves_the_attempt(self):
        run = self.Run.objects.create(**persistence.run_fields(self.initial))
        with patch("apps.inspections.agent.perf_counter_ns", return_value=0):
            done = self.attempt(run, self.initial, view("right", "POSSIBLE_BLUR"))
        for change in ({"outcome": "READY_FOR_REVIEW"}, {"duration_ms": -1}):
            with self.subTest(change=change), self.assertRaises(IntegrityError), transaction.atomic():
                self.Step.objects.filter(run=run).update(**change)
        row = self.Step.objects.values().get(run=run)
        record = persistence.restore_step(row, run_id=run.pk, progress=done)
        self.assertEqual((record.step.outcome, record.step.duration_ms), ("RETAKE_REQUIRED", 0))

    def test_saving_progress_preserves_creation_time_and_advances_updated_at(self):
        with patch("django.utils.timezone.now", return_value=self.now):
            run = self.Run.objects.create(**persistence.run_fields(self.initial))
        self.assertEqual((run.created_at, run.updated_at), (self.now, self.now))
        later = self.now + timedelta(minutes=1)
        with patch("django.utils.timezone.now", return_value=later):
            self.attempt(run, self.initial, view("right"))
        run.refresh_from_db()
        self.assertEqual((run.created_at, run.updated_at), (self.now, later))
