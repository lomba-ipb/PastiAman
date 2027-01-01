"""Exercise presell leases with independent connections and real commits."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import Mock, patch

from django.db import connections

from integrations.gemini import GeminiUnavailable

from . import persistence, services
from .test_agent import SCRATCH, view
from .test_persistence import InspectionDatabaseCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE

TIMEOUT = 10


class ConcurrentAttemptTests(InspectionDatabaseCase):
    @contextmanager
    def database(self):
        """Swap only this thread's connection, keeping Django's test database intact."""
        original = connections["default"]
        db = original.copy()
        if db.vendor == "sqlite":
            db.settings_dict["NAME"] = self.filename
        connections["default"] = db
        try:
            yield
        finally:
            connections["default"] = original
            db.close()

    def setUp(self):
        self.filename = Path(self.enterContext(TemporaryDirectory())) / "runs.sqlite3"
        self.enterContext(self.database())
        super().setUp()
        self.storage = {"photo-right": INTACT_SHOE.read_bytes(), "damaged-right": DAMAGED_SHOE.read_bytes()}
        self.load = Mock(side_effect=self.storage.__getitem__)
        self.inspect = self.enterContext(patch("apps.inspections.tools.inspect_photo_view"))
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=2))

    def create_run(self, progress):
        return self.Run.objects.create(**persistence.run_fields(progress))

    def submit(self, run, scope, start=None):
        def worker():
            with self.database():
                current = self.Run.objects.get(pk=run.pk)
                before = self.reload(current, scope)
                if start:
                    start.wait(TIMEOUT)
                return services.execute_presell_attempt(current, before, self.load, clock=lambda: self.now)

        return self.pool.submit(worker)

    def assert_saved(self, run, scope, defects=(), outcomes=("SUCCEEDED",)):
        run.refresh_from_db()
        self.assertIsNone(run.lease_token)
        self.assertIsNone(run.lease_expires_at)
        done = self.reload(run, scope)
        self.assertIsNone(done.retry)
        rows = run.steps.order_by("sequence").values()
        records = [persistence.restore_step(row, run_id=run.pk, progress=done) for row in rows]
        self.assertEqual(tuple(r.step.outcome for r in records), outcomes)
        self.assertEqual(tuple(done.steps), tuple(r.step for r in records))
        self.assertEqual(records[-1].step.evidence_id, scope.photos[0].evidence_id)
        self.assertEqual(records[-1].result.defects, list(defects))

    def race(self, run, scope):
        start, skipped = Barrier(2), Event()

        def inspect(category, angle, data):
            self.assertTrue(skipped.wait(TIMEOUT), "Competing request did not skip the active lease")
            return view(angle)

        self.inspect.side_effect = inspect
        futures = [self.submit(run, scope, start) for _ in range(2)]
        completed = as_completed(futures, timeout=TIMEOUT)
        try:
            self.assertIsNone(next(completed).result())
        finally:
            skipped.set()
        self.assertEqual(next(completed).result().outcome, "SUCCEEDED")
        self.load.assert_called_once_with("photo-right")
        self.inspect.assert_called_once_with("shoes", "right", self.storage["photo-right"])

    def test_twenty_rounds_of_competing_claims_save_one_step_per_run(self):
        for index in range(20):
            with self.subTest(round=index):
                self.load.reset_mock()
                self.inspect.reset_mock()
                run = self.create_run(self.initial)
                self.race(run, self.initial)
                self.assert_saved(run, self.initial)
        self.assertEqual(self.Step.objects.count(), 20)

    def pause_inspection(self, run, defects=()):
        started, finish = Event(), Event()
        self.addCleanup(finish.set)

        def inspect(category, angle, data):
            started.set()
            self.assertTrue(finish.wait(TIMEOUT), "Inspection was never resumed")
            return view(angle, defects=defects)

        self.inspect.side_effect = inspect
        future = self.submit(run, self.initial)
        if not started.wait(TIMEOUT):
            future.result(TIMEOUT)
            self.fail("Worker did not reach the inspection")
        return future, finish

    def test_duplicate_while_inspecting_skips_storage_and_provider(self):
        run = self.create_run(self.initial)
        first, finish = self.pause_inspection(run)
        self.assertIsNone(self.submit(run, self.initial).result(TIMEOUT))
        self.assertEqual(self.reload(run, self.initial), self.initial)
        self.assertFalse(run.steps.exists())
        finish.set()
        self.assertEqual(first.result(TIMEOUT).sequence, 1)
        self.assertIsNone(self.submit(run, self.initial).result(TIMEOUT))
        self.load.assert_called_once_with("photo-right")
        self.assertEqual(self.inspect.call_count, 1)
        self.assert_saved(run, self.initial)

    def test_abandoned_lease_recovers_at_expiry(self):
        run = self.create_run(self.initial)
        # Simulate a worker exiting without running the service's exception cleanup.
        self.inspect.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.submit(run, self.initial).result(TIMEOUT)
        self.inspect.side_effect = None
        self.inspect.return_value = view("right")
        start = self.now
        for seconds in (30, 59):
            self.now = start + timedelta(seconds=seconds)
            self.assertIsNone(self.submit(run, self.initial).result(TIMEOUT))
        self.load.assert_called_once_with("photo-right")
        self.assertFalse(run.steps.exists())
        self.now = start + timedelta(seconds=60)
        self.assertEqual(self.submit(run, self.initial).result(TIMEOUT).sequence, 1)
        self.assert_saved(run, self.initial)

    def test_late_worker_cannot_commit_or_release_replacement(self):
        run = self.create_run(self.initial)
        late, finish_late = self.pause_inspection(run, [SCRATCH])
        self.now += timedelta(seconds=60)
        replacement, finish_new = self.pause_inspection(run)
        run.refresh_from_db()
        owner = run.lease_token
        self.assertIsNotNone(owner)
        self.now += timedelta(seconds=5)
        finish_late.set()
        with self.assertRaises(ValueError):
            late.result(TIMEOUT)
        run.refresh_from_db()
        self.assertEqual(run.lease_token, owner)
        self.assertEqual(self.reload(run, self.initial), self.initial)
        self.assertFalse(run.steps.exists())
        self.now += timedelta(seconds=5)
        finish_new.set()
        self.assertEqual(replacement.result(TIMEOUT).sequence, 1)
        self.assert_saved(run, self.initial)

    def test_only_one_retry_at_provider_deadline_preserves_failure(self):
        run = self.create_run(self.initial)
        self.inspect.side_effect = GeminiUnavailable("offline", 90)
        first = self.submit(run, self.initial).result(TIMEOUT)
        self.assertEqual(first.error_code, "PROVIDER_UNAVAILABLE")
        self.now += timedelta(seconds=89)
        self.load.reset_mock()
        self.inspect.reset_mock()
        early = [self.submit(run, self.initial) for _ in range(2)]
        self.assertEqual([f.result(TIMEOUT) for f in early], [None, None])
        self.load.assert_not_called()
        self.now += timedelta(seconds=1)
        self.race(run, self.initial)
        self.assert_saved(run, self.initial, outcomes=("FAILED", "SUCCEEDED"))
        self.assertEqual(run.steps.get(sequence=1).pk, first.pk)

    def test_independent_runs_overlap_without_mixing_findings(self):
        def check_owners():
            owners = set(self.Run.objects.values_list("lease_token", flat=True))
            self.assertNotIn(None, owners)
            self.assertEqual(len(owners), 2)

        both = Barrier(2, action=check_owners)

        def inspect(category, angle, data):
            both.wait(TIMEOUT)
            return view(angle, defects=[SCRATCH] if data == self.storage["damaged-right"] else [])

        self.inspect.side_effect = inspect
        photo = self.initial.photos[0].model_copy(update={"evidence_id": "damaged-right"})
        other = self.initial.model_copy(update={"deal_id": "other", "revision_id": "r2", "photos": (photo,)})
        intact, damaged = self.create_run(self.initial), self.create_run(other)
        first, second = self.submit(intact, self.initial), self.submit(damaged, other)
        first.result(TIMEOUT)
        second.result(TIMEOUT)
        self.assert_saved(intact, self.initial)
        self.assert_saved(damaged, other, [SCRATCH])
