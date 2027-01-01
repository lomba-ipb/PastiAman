from django.db import DatabaseError, IntegrityError, connection

from integrations.gemini import GeminiUnavailable

from . import agent, persistence, services
from .test_agent import SCRATCH, view
from .test_persistence import InspectionDatabaseCase


class SavePresellAttemptTests(InspectionDatabaseCase):
    def setUp(self):
        super().setUp()
        self.run = self.Run.objects.create(**persistence.run_fields(self.initial))

    def snapshot(self):
        return (
            self.Run.objects.values().get(pk=self.run.pk),
            list(self.Step.objects.filter(run=self.run).order_by("sequence").values()),
        )

    def test_duplicate_sequence_rolls_back_the_checkpoint_and_timestamp(self):
        # Simulate an existing step with a checkpoint still waiting for that sequence.
        self.attempt(self.run, self.initial, view("right", defects=[SCRATCH]))
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(self.initial))
        original = self.snapshot()
        with self.assertRaises(IntegrityError):
            self.attempt(self.run, self.initial, view("right"))
        self.assertEqual(self.snapshot(), original)

    def test_failure_during_either_write_preserves_pending_retry_and_allows_recovery(self):
        pending = self.attempt(self.run, self.initial, GeminiUnavailable("offline", 90))
        original = self.snapshot()
        done = self.advance(pending, view("right", defects=[SCRATCH]))
        now = pending.retry.retry_at
        token = services.acquire_presell_lease(self.run, pending, now=now)
        reserved = self.snapshot()

        def save():
            return services.save_presell_attempt(self.run, pending, done, token=token, clock=lambda: now)

        def fail_after_write(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.startswith(operation) and (operation == "INSERT" or "checkpoint" in sql):
                raise DatabaseError("Interrupted write")
            return result

        for operation in ("UPDATE", "INSERT"):
            with self.subTest(operation=operation), connection.execute_wrapper(fail_after_write):
                with self.assertRaisesMessage(DatabaseError, "Interrupted write"):
                    save()
                self.assertEqual(self.snapshot(), reserved)

        step = save()
        self.assertIsNone(step.run.lease_token)
        self.assertIsNone(self.snapshot()[0]["lease_expires_at"])
        self.assertEqual((step.sequence, step.outcome), (2, "SUCCEEDED"))
        self.assertEqual(step.run.checkpoint, agent.serialize_checkpoint(done))
        self.assertEqual(self.reload(self.run, done), done)
        self.assertEqual(self.snapshot()[1][0], original[1][0])
        self.assertEqual(self.Step.objects.count(), 2)

    def test_early_retry_and_completed_calls_do_no_database_work(self):
        before = self.initial
        for result in (GeminiUnavailable("offline", 90), view("right")):
            before = self.attempt(self.run, before, result)
            after = agent.resume_presell_inspection(before, self.fail, now=self.now)
            with self.assertNumQueries(0):
                self.assertIsNone(services.save_presell_attempt(self.run, before, after))

    def test_stale_attempt_cannot_overwrite_saved_history(self):
        done = self.advance(self.initial, view("right"))
        self.attempt(self.run, self.initial, view("right", defects=[SCRATCH]))
        original = self.snapshot()
        with self.assertRaises(ValueError):
            services.save_presell_attempt(self.run, self.initial, done)
        self.assertEqual(self.snapshot(), original)

    def test_foreign_scope_cannot_be_assigned_to_the_run(self):
        original = self.snapshot()
        for change in ({"deal_id": "other"}, {"revision_id": "other"}):
            before = self.initial.model_copy(update=change)
            after = self.advance(before, view("right"))
            with self.subTest(change=change), self.assertRaises(ValueError):
                services.save_presell_attempt(self.run, before, after)
            self.assertEqual(self.snapshot(), original)

    def test_invalid_result_is_rejected_before_writing(self):
        invalid = view("right").model_copy(update={"observation": ""})
        after = self.advance(self.initial, invalid)
        with self.assertNumQueries(0), self.assertRaises(ValueError):
            services.save_presell_attempt(self.run, self.initial, after)
