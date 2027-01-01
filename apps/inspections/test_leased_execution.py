from datetime import timedelta
from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction

from integrations.gemini import GeminiConfigurationError, GeminiUnavailable

from . import persistence, services
from .test_agent import DETAIL, SCRATCH, closeup, view
from .test_persistence import InspectionDatabaseCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE
from .test_summary import checkpoint


class LeasedExecutionTests(InspectionDatabaseCase):
    def setUp(self):
        super().setUp()
        self.run = self.Run.objects.create(**persistence.run_fields(self.initial))
        self.load = Mock(return_value=INTACT_SHOE.read_bytes())
        self.inspect = self.enterContext(patch("apps.inspections.tools.inspect_photo_view"))
        self.inspect.return_value = view("right")

    def execute(self, progress=None):
        return services.execute_presell_attempt(
            self.run, progress or self.initial, self.load, clock=lambda: self.now,
        )

    def assert_released(self):
        self.run.refresh_from_db()
        self.assertIsNone(self.run.lease_token)
        self.assertIsNone(self.run.lease_expires_at)

    def test_reserves_before_storage_and_inspects_outside_transactions(self):
        def load(key):
            self.assertTrue(connection.get_autocommit())
            self.assertIsNotNone(self.Run.objects.get(pk=self.run.pk).lease_token)
            return DAMAGED_SHOE.read_bytes()

        def inspect(category, angle, data):
            self.assertTrue(connection.get_autocommit())
            self.assertEqual(data, DAMAGED_SHOE.read_bytes())
            return view(angle, defects=[SCRATCH])

        self.load.side_effect = load
        self.inspect.side_effect = inspect
        step = self.execute()
        self.assert_released()
        done = self.reload(self.run, self.initial)
        self.assertEqual(done.results["photo-right"].defects, [SCRATCH])
        self.assertEqual((step.sequence, step.outcome), (1, "SUCCEEDED"))
        self.assertIsNone(self.execute(done))
        self.load.assert_called_once_with("photo-right")
        self.assertEqual(self.Step.objects.count(), 1)

    def test_rejects_outer_transaction_and_foreign_revision_before_loading(self):
        with transaction.atomic(), self.assertRaises(RuntimeError):
            self.execute()
        with self.assertRaises(ValueError):
            self.execute(self.initial.model_copy(update={"revision_id": "other"}))
        self.load.assert_not_called()
        self.assert_released()

    def test_closeup_retake_is_recorded_and_released(self):
        progress = checkpoint([DETAIL])
        self.run = self.Run.objects.create(**persistence.run_fields(progress))
        with patch("apps.inspections.tools.inspect_defect_closeup", return_value=closeup(False)):
            step = self.execute(progress)
        self.assertEqual((step.action, step.outcome), ("INSPECT_CLOSEUP", "RETAKE_REQUIRED"))
        self.assert_released()
        self.assertEqual(self.reload(self.run, progress).results["detail"].retake_reason, "UNCLEAR_VIEW")

    def test_retry_waits_from_failure_time_and_recovers_at_deadline(self):
        def unavailable(*args):
            self.now += timedelta(seconds=9)
            raise GeminiUnavailable("offline", 90)

        self.inspect.side_effect = unavailable
        self.assertEqual(self.execute().error_code, "PROVIDER_UNAVAILABLE")
        self.assert_released()
        pending = self.reload(self.run, self.initial)
        self.assertEqual(pending.retry.retry_at, self.now + timedelta(seconds=90))
        self.now += timedelta(seconds=89)
        self.assertIsNone(self.execute(pending))
        self.load.assert_called_once_with("photo-right")
        self.now += timedelta(seconds=1)
        self.inspect.side_effect = None
        self.assertEqual(self.execute(pending).sequence, 2)
        self.assertIsNone(self.reload(self.run, pending).retry)
        self.assert_released()

    def test_storage_outage_retries_then_configuration_failure_stops(self):
        self.load.side_effect = OSError()
        self.assertEqual(self.execute().error_code, "EVIDENCE_UNAVAILABLE")
        self.inspect.assert_not_called()
        self.assert_released()
        pending = self.reload(self.run, self.initial)
        self.now = pending.retry.retry_at
        self.load.side_effect = None
        self.inspect.side_effect = GeminiConfigurationError("unavailable")
        self.assertEqual(self.execute(pending).run.status, "FAILED")
        self.assert_released()
        self.assertIsNone(self.execute(self.reload(self.run, pending)))

    def test_denial_and_unexpected_errors_release_without_activity(self):
        for error in (PermissionDenied, RuntimeError):
            self.load.side_effect = error
            with self.assertRaises(error):
                self.execute()
            self.assert_released()
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())

    def test_failed_insert_rolls_back_and_releases_for_next_request(self):
        def interrupt(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.startswith("INSERT"):
                raise DatabaseError("Interrupted insert")
            return result

        with connection.execute_wrapper(interrupt), self.assertRaises(DatabaseError):
            self.execute()
        self.assert_released()
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())
        self.assertEqual(self.execute().sequence, 1)

    def test_response_at_expiry_is_discarded_even_without_a_replacement(self):
        def slow_result(*args):
            self.now += timedelta(seconds=60)
            return view("right")

        self.inspect.side_effect = slow_result
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())
        self.inspect.side_effect = None
        self.assertEqual(self.execute().sequence, 1)
        self.assert_released()

    def test_late_result_cannot_overwrite_or_release_replacement(self):
        other = self.Run.objects.get(pk=self.run.pk)

        def slow_result(*args):
            self.now += timedelta(seconds=10)
            self.assertIsNone(services.execute_presell_attempt(other, self.initial, self.fail, clock=lambda: self.now))
            self.now += timedelta(seconds=51)
            self.replacement = services.acquire_presell_lease(other, self.initial, now=self.now)
            self.assertIsNotNone(self.replacement)
            self.now += timedelta(seconds=4)
            return view("right", defects=[SCRATCH])

        self.inspect.side_effect = slow_result
        with self.assertRaises(ValueError):
            self.execute()
        other.refresh_from_db()
        self.assertEqual(other.lease_token, self.replacement)
        self.assertFalse(self.Step.objects.exists())
        self.now += timedelta(seconds=5)
        after = self.advance(self.initial, view("right"))
        services.save_presell_attempt(other, self.initial, after, token=self.replacement, clock=lambda: self.now)
        self.assertEqual(self.Step.objects.get().sequence, 1)
        self.assertEqual(self.reload(other, self.initial).results["photo-right"].defects, [])
        self.assert_released()
