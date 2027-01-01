"""Exercise presell persistence against temporary UUID relationships."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, models, transaction
from django.db.models.deletion import ProtectedError

from integrations.gemini import GeminiUnavailable

from . import agent, persistence, services
from .schemas import InspectionPhoto, PresellProgress
from .test_agent import SCRATCH, view
from .test_persistence import InspectionDatabaseCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE


class InspectionRelationshipTests(InspectionDatabaseCase):
    def scope_models(self):
        class Deal(models.Model):
            id = models.UUIDField(primary_key=True, default=uuid4)

        class Evidence(models.Model):
            id = models.UUIDField(primary_key=True, default=uuid4)
            deal = models.ForeignKey(Deal, on_delete=models.PROTECT)
            angle = models.TextField()

        class Revision(models.Model):
            id = models.UUIDField(primary_key=True, default=uuid4)
            deal = models.ForeignKey(Deal, on_delete=models.PROTECT)
            photos = models.ManyToManyField(Evidence)

        self.create_tables(Deal, Evidence, Revision)
        self.Deal, self.Evidence, self.Revision = Deal, Evidence, Revision
        return Deal, Revision, Evidence

    def setUp(self):
        super().setUp()
        self.deal = self.Deal.objects.create()
        self.original = self.Evidence.objects.create(deal=self.deal, angle="right")
        self.revision = self.Revision.objects.create(deal=self.deal)
        self.revision.photos.add(self.original)
        self.initial = self.scope(self.revision)
        self.run = self.Run.objects.create(**persistence.run_fields(self.initial))
        self.storage = {str(self.original.pk): DAMAGED_SHOE}

    def scope(self, revision):
        photos = list(revision.photos.order_by("angle"))
        if any(photo.deal_id != revision.deal_id for photo in photos):
            raise ValueError("Evidence belongs to another deal")
        return PresellProgress(
            deal_id=str(revision.deal_id), revision_id=str(revision.pk),
            photos=tuple(InspectionPhoto(evidence_id=str(p.pk), kind="GUIDED", angle=p.angle) for p in photos),
        )

    def inspect(self, run, now, *, unavailable=False):
        before = self.reload(run, self.scope(run.revision))

        def mock_result(category, angle, data):
            if unavailable:
                raise GeminiUnavailable("Temporary outage", 90)
            if data == DAMAGED_SHOE.read_bytes():
                return view(angle, defects=[SCRATCH])
            if data == INTACT_SHOE.read_bytes():
                return view(angle)
            self.fail("Unexpected original")

        with patch("apps.inspections.tools.inspect_photo_view", side_effect=mock_result):
            after = agent.resume_presell_inspection(before, lambda key: self.storage[key].read_bytes(), now=now)
        services.save_presell_attempt(run, before, after)
        run.refresh_from_db()
        return self.reload(run, self.scope(run.revision))

    def test_uuid_foreign_keys_restore_checkpoint_and_finding(self):
        done = self.inspect(self.run, self.now)
        row = self.Step.objects.values().get(run=self.run)
        record = persistence.restore_step(row, run_id=self.run.pk, progress=done)
        self.assertEqual(row["evidence_id"], self.original.pk)
        self.assertEqual(record.result.defects, [SCRATCH])

    def test_matching_checkpoint_cannot_link_a_revision_from_another_deal(self):
        other = self.Revision.objects.create(deal=self.Deal.objects.create())
        invalid = self.initial.model_copy(update={"revision_id": str(other.pk), "photos": ()})
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(invalid))
        with self.assertRaises(ValueError):
            self.inspect(self.Run.objects.get(pk=self.run.pk), self.now)
        self.assertFalse(self.Step.objects.exists())

    def test_corrupt_checkpoint_cannot_be_restored_from_valid_relations(self):
        self.Run.objects.filter(pk=self.run.pk).update(checkpoint={"schema_version": 1})
        with self.assertRaises(ValueError):
            self.reload(self.run, self.scope(self.revision))

    def test_foreign_photo_link_makes_the_revision_invalid(self):
        foreign = self.Evidence.objects.create(deal=self.Deal.objects.create(), angle="front")
        self.revision.photos.add(foreign)
        with self.assertRaises(ValueError):
            self.reload(self.run, self.scope(self.revision))

    def test_unlinked_original_from_same_deal_cannot_start_an_inspection(self):
        photo = self.Evidence.objects.create(deal=self.deal, angle="right")
        self.storage[str(photo.pk)] = INTACT_SHOE
        other = self.Revision.objects.create(deal=self.deal)
        other.photos.add(photo)
        invalid = self.initial.model_copy(update={"photos": self.scope(other).photos})
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(invalid))
        with self.assertRaises(ValueError):
            self.inspect(self.run, self.now)
        self.assertFalse(self.Step.objects.exists())

    def test_step_rejects_photo_from_another_revision_or_deal(self):
        done = self.inspect(self.run, self.now)
        for deal in (self.deal, self.Deal.objects.create()):
            photo = self.Evidence.objects.create(deal=deal, angle="right")
            self.Revision.objects.create(deal=deal).photos.add(photo)
            self.Step.objects.filter(run=self.run).update(evidence=photo)
            row = self.Step.objects.values().get(run=self.run)
            with self.subTest(deal=deal.pk), self.assertRaises(ValueError):
                persistence.restore_step(row, run_id=self.run.pk, progress=done)

    def test_history_protects_run_revision_and_original(self):
        self.inspect(self.run, self.now)
        for target in (self.run, self.revision, self.original, self.deal):
            with self.subTest(target=target), self.assertRaises(ProtectedError):
                target.delete()
        self.assertEqual(self.Step.objects.get().evidence_id, self.original.pk)

    def test_sequence_constraints_are_per_run(self):
        done = self.inspect(self.run, self.now)
        fields = persistence.step_fields(self.run.pk, self.initial, done)
        for sequence in (0, 1):
            with self.subTest(sequence=sequence), self.assertRaises(IntegrityError), transaction.atomic():
                self.Step.objects.create(**(fields | {"sequence": sequence}))
        second = self.Run.objects.create(**persistence.run_fields(self.initial))
        self.inspect(second, self.now)
        self.assertEqual(self.Step.objects.filter(sequence=1).count(), 2)

    def test_retry_keeps_failure_and_recovered_finding_for_the_same_original(self):
        pending = self.inspect(self.run, self.now, unavailable=True)
        self.assertEqual(pending.retry.retry_at, self.now + timedelta(seconds=90))
        updated_at = self.run.updated_at
        self.inspect(self.run, self.now + timedelta(seconds=89))
        self.assertEqual(self.run.updated_at, updated_at)
        self.assertEqual(self.Step.objects.count(), 1)
        token = services.acquire_presell_lease(self.run, pending, now=pending.retry.retry_at)
        self.assertTrue(services.release_presell_lease(self.run, token, now=pending.retry.retry_at))
        done = self.inspect(self.run, pending.retry.retry_at)
        rows = self.Step.objects.filter(run=self.run, evidence=self.original).order_by("sequence").values()
        failed, recovered = [persistence.restore_step(row, run_id=self.run.pk, progress=done) for row in rows]
        self.assertEqual((failed.sequence, failed.result.error_code), (1, "PROVIDER_UNAVAILABLE"))
        self.assertEqual((recovered.sequence, recovered.result.defects), (2, [SCRATCH]))

    def test_replacing_damaged_shoe_keeps_finding_only_on_original_revision(self):
        old = self.inspect(self.run, self.now)
        replacement = self.Evidence.objects.create(deal=self.deal, angle="right")
        self.storage[str(replacement.pk)] = INTACT_SHOE
        revision = self.Revision.objects.create(deal=self.deal)
        revision.photos.add(replacement)
        revised = agent.update_presell_evidence(
            old, self.scope(revision).photos, deal_id=str(self.deal.pk),
            previous_revision_id=str(self.revision.pk), revision_id=str(revision.pk),
        )
        new = self.Run.objects.create(**persistence.run_fields(revised))
        current = self.inspect(new, self.now + timedelta(minutes=1))
        self.assertFalse(agent.build_presell_summary(current).findings)
        self.assertEqual(self.Step.objects.get(run=new, evidence=replacement).sequence, 2)
        previous = self.reload(self.run, self.scope(self.revision))
        row = self.Step.objects.values().get(run=self.run, evidence=self.original)
        record = persistence.restore_step(row, run_id=self.run.pk, progress=previous)
        self.assertEqual(record.result.defects, [SCRATCH])
        with self.assertRaises(ValueError):
            persistence.restore_step(row, run_id=self.run.pk, progress=current)
