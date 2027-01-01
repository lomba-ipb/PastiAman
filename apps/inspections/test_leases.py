from datetime import timedelta
from uuid import UUID, uuid4

from django.db import IntegrityError, transaction

from integrations.gemini import GeminiConfigurationError, GeminiUnavailable

from . import persistence, services
from .test_agent import ANGLES, DETAIL, guided, view
from .test_persistence import InspectionDatabaseCase
from .test_summary import checkpoint


class PresellLeaseTests(InspectionDatabaseCase):
    def setUp(self):
        super().setUp()
        self.run = self.Run.objects.create(**persistence.run_fields(self.initial))
        self.other_request = self.Run.objects.get(pk=self.run.pk)

    def test_database_rejects_partial_leases(self):
        for change in ({"lease_token": uuid4()}, {"lease_expires_at": self.now}):
            with self.subTest(change=change), self.assertRaises(IntegrityError), transaction.atomic():
                self.Run.objects.filter(pk=self.run.pk).update(**change)

    def test_only_owner_can_release_and_claiming_does_not_advance_progress(self):
        original = self.Run.objects.values().get(pk=self.run.pk)
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        self.assertIsInstance(token, UUID)
        self.assertIsNone(services.acquire_presell_lease(self.other_request, self.initial, now=self.now))
        self.assertFalse(services.release_presell_lease(self.other_request, uuid4(), now=self.now))
        self.run.refresh_from_db()
        self.assertEqual(self.run.lease_token, token)
        self.assertEqual(self.run.lease_expires_at, self.now + timedelta(seconds=60))
        self.assertTrue(services.release_presell_lease(self.run, token, now=self.now))
        self.assertFalse(services.release_presell_lease(self.run, token, now=self.now))
        self.assertEqual(self.Run.objects.values().get(pk=self.run.pk), original)
        self.assertFalse(self.Step.objects.exists())

    def test_expired_owner_cannot_clear_replacement_at_deadline(self):
        first = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        early = self.now + timedelta(seconds=59)
        deadline = self.now + timedelta(seconds=60)
        self.assertIsNone(services.acquire_presell_lease(self.other_request, self.initial, now=early))
        self.assertFalse(services.release_presell_lease(self.run, first, now=deadline))
        replacement = services.acquire_presell_lease(self.other_request, self.initial, now=deadline)
        self.assertIsInstance(replacement, UUID)
        self.assertNotEqual(first, replacement)
        self.assertFalse(services.release_presell_lease(self.run, first, now=deadline))
        self.assertTrue(services.release_presell_lease(self.other_request, replacement, now=deadline))

    def test_independent_runs_can_reserve_guided_and_closeup_work(self):
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        detail = checkpoint([DETAIL])
        other = self.Run.objects.create(**persistence.run_fields(detail))
        second = services.acquire_presell_lease(other, detail, now=self.now)
        self.assertIsInstance(second, UUID)
        self.assertNotEqual(token, second)
        self.assertFalse(services.release_presell_lease(other, token, now=self.now))
        self.assertTrue(services.release_presell_lease(other, second, now=self.now))

    def test_retry_becomes_eligible_at_provider_deadline(self):
        pending = self.attempt(self.run, self.initial, GeminiUnavailable("offline", 90))
        early = self.now + timedelta(seconds=89)
        self.assertIsNone(services.acquire_presell_lease(self.run, pending, now=early))
        self.assertIsInstance(services.acquire_presell_lease(self.run, pending, now=pending.retry.retry_at), UUID)
        self.assertEqual(self.Step.objects.count(), 1)

    def test_unowned_save_cannot_advance_a_reserved_run(self):
        after = self.advance(self.initial, view("right"))
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        with self.assertRaises(ValueError):
            services.save_presell_attempt(self.other_request, self.initial, after)
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())
        self.assertTrue(services.release_presell_lease(self.run, token, now=self.now))

    def test_save_rejects_wrong_expired_and_released_tokens(self):
        after = self.advance(self.initial, view("right"))
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        deadline = self.now + timedelta(seconds=60)

        def save(key, when):
            services.save_presell_attempt(self.run, self.initial, after, token=key, clock=lambda: when)

        with self.assertRaises(ValueError):
            save(uuid4(), self.now)
        with self.assertRaises(ValueError):
            save(token, deadline)
        replacement = services.acquire_presell_lease(self.run, self.initial, now=deadline)
        self.assertTrue(services.release_presell_lease(self.run, replacement, now=deadline))
        with self.assertRaises(ValueError):
            save(replacement, deadline)
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())

    def test_no_claim_when_waiting_for_evidence_failed_or_ready_for_review(self):
        failed = self.advance(self.initial, GeminiConfigurationError("unavailable"))
        ready = checkpoint(map(guided, ANGLES), {f"photo-{angle}": view(angle) for angle in ANGLES})
        for progress in (checkpoint(), failed, ready):
            run = self.Run.objects.create(**persistence.run_fields(progress))
            with self.subTest(status=run.status):
                self.assertIsNone(services.acquire_presell_lease(run, progress, now=self.now))
                run.refresh_from_db()
                self.assertIsNone(run.lease_token)

    def test_stale_or_foreign_checkpoint_never_leaves_a_lease(self):
        for change in ({"deal_id": "other"}, {"revision_id": "other"}, {"photos": (guided("sole"),)}):
            foreign = self.initial.model_copy(update=change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                services.acquire_presell_lease(self.run, foreign, now=self.now)
        self.attempt(self.run, self.initial, view("right"))
        with self.assertRaises(ValueError):
            services.acquire_presell_lease(self.other_request, self.initial, now=self.now)
        self.run.refresh_from_db()
        self.assertIsNone(self.run.lease_token)

    def test_corrupt_checkpoint_rejects_claim_without_replacing_expired_owner(self):
        first = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        self.Run.objects.filter(pk=self.run.pk).update(checkpoint={})
        with self.assertRaises(ValueError):
            services.acquire_presell_lease(self.run, self.initial, now=self.now + timedelta(seconds=60))
        self.run.refresh_from_db()
        self.assertEqual(self.run.lease_token, first)

    def test_naive_clock_is_rejected_for_claim_and_release(self):
        naive = self.now.replace(tzinfo=None)
        with self.assertRaises(ValueError):
            services.acquire_presell_lease(self.run, self.initial, now=naive)
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        with self.assertRaises(ValueError):
            services.release_presell_lease(self.run, token, now=naive)
        self.assertTrue(services.release_presell_lease(self.run, token, now=self.now))
