import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from django.db import IntegrityError, connection, models, transaction
from django.test import TransactionTestCase
from django.test.utils import isolate_apps

from integrations.gemini import GeminiUnavailable

from . import agent, persistence
from .test_agent import ANGLES, SCRATCH, guided, view
from .test_summary import checkpoint


@isolate_apps("apps.inspections")
class InspectionDatabaseCase(TransactionTestCase):
    now = datetime(2026, 1, 1, 12, 30, 0, 123456, tzinfo=UTC)

    def scope_models(self):
        return None, None, None

    def setUp(self):
        Deal, Revision, Evidence = self.scope_models()

        class RunFixture(models.Model):
            id = models.UUIDField(primary_key=True, default=uuid.uuid4)
            if Deal is None:
                deal_id = models.TextField()
                revision_id = models.TextField()
            else:
                deal = models.ForeignKey(Deal, on_delete=models.PROTECT)
                revision = models.ForeignKey(Revision, on_delete=models.PROTECT)
            stage = models.TextField()
            status = models.TextField()
            schema_version = models.PositiveIntegerField()
            checkpoint = models.JSONField()

        class StepFixture(models.Model):
            run = models.ForeignKey(RunFixture, on_delete=models.PROTECT)
            sequence = models.PositiveIntegerField()
            if Evidence is None:
                evidence_id = models.TextField()
            else:
                evidence = models.ForeignKey(Evidence, on_delete=models.PROTECT)
            action = models.TextField()
            tool = models.TextField()
            function_name = models.TextField(null=True)
            outcome = models.TextField()
            error_code = models.TextField(null=True)
            started_at = models.DateTimeField()
            duration_ms = models.PositiveIntegerField()
            record = models.JSONField()

            class Meta:
                constraints = [
                    models.UniqueConstraint(fields=("run", "sequence"), name="fixture_run_sequence"),
                    models.CheckConstraint(condition=models.Q(sequence__gte=1), name="fixture_positive_sequence"),
                ]

        self.Run, self.Step = RunFixture, StepFixture
        self.create_tables(self.Run, self.Step)
        self.initial = checkpoint([guided("right")])

    def create_tables(self, *tables):
        for model in tables:
            with connection.schema_editor() as editor:
                editor.create_model(model)
            self.addCleanup(self.drop_table, model)

    def drop_table(self, model):
        with connection.schema_editor() as editor:
            editor.delete_model(model)

    def reload(self, run, expected):
        return persistence.restore_run(
            self.Run.objects.values().get(pk=run.pk), run_id=run.pk, deal_id=expected.deal_id,
            revision_id=expected.revision_id, photos=expected.photos,
        )

    def attempt(self, run, before, result):
        now = before.retry.retry_at if before.retry else self.now
        with patch("apps.inspections.tools.inspect_photo_view", side_effect=[result]):
            after = agent.resume_presell_inspection(before, Mock(return_value=b"fixture"), now=now)
        self.Run.objects.filter(pk=run.pk).update(**persistence.run_fields(after))
        self.Step.objects.create(**persistence.step_fields(run.pk, before, after))
        return self.reload(run, after)


class PersistenceTests(InspectionDatabaseCase):
    def test_fresh_and_review_ready_runs_round_trip_through_json_field(self):
        progress = checkpoint(map(guided, ANGLES))
        run = self.Run.objects.create(**persistence.run_fields(progress))
        self.assertEqual((run.stage, run.status, run.schema_version), ("PRESELL", "PENDING", 1))
        self.assertEqual(self.reload(run, progress), progress)
        results = [view(a, defects=[SCRATCH] if a == "right" else []) for a in ANGLES]
        with patch("apps.inspections.tools.inspect_photo_view", side_effect=results):
            for _ in ANGLES:
                progress = agent.resume_presell_inspection(progress, Mock(return_value=b"fixture"), now=self.now)
        self.Run.objects.filter(pk=run.pk).update(**persistence.run_fields(progress))
        restored = self.reload(run, progress)
        self.assertEqual(restored, progress)
        summary = agent.build_presell_summary(restored)
        self.assertTrue(summary.ready_for_review)
        self.assertEqual(summary.findings[0].evidence_id, "photo-right")

    def test_rejects_foreign_scope_or_inconsistent_run_columns(self):
        run = self.Run.objects.create(**persistence.run_fields(self.initial))
        with self.assertRaises(ValueError):
            persistence.restore_run(self.Run.objects.values().get(pk=run.pk), run_id=uuid.uuid4(),
                                    deal_id="deal", revision_id="r1", photos=self.initial.photos)
        for change in ({"deal_id": "other"}, {"revision_id": "r2"}, {"photos": (guided("front"),)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.reload(run, self.initial.model_copy(update=change))
        foreign = run.checkpoint["progress"] | {"revision_id": "r2"}
        for field, value in (("status", "FAILED"), ("schema_version", 2), ("stage", "POSTSELL"),
                             ("deal_id", "other"), ("revision_id", "r2"),
                             ("checkpoint", run.checkpoint | {"progress": foreign}),
                             ("checkpoint", run.checkpoint | {"schema_version": 2})):
            self.Run.objects.filter(pk=run.pk).update(**{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.reload(run, self.initial)
            run.save()

    def test_retry_survives_reload_and_both_records_remain_readable(self):
        run = self.Run.objects.create(**persistence.run_fields(self.initial))
        pending = self.attempt(run, self.initial, GeminiUnavailable("private provider details", 90))
        self.assertEqual(pending.retry.retry_at, self.now + timedelta(seconds=90))
        early = agent.resume_presell_inspection(pending, Mock(), now=self.now)
        self.assertIsNone(persistence.step_fields(run.pk, pending, early))
        result = view("right", defects=[SCRATCH]).model_copy(update={"function_name": "record_view_observations"})
        done = self.attempt(run, pending, result)
        rows = self.Step.objects.filter(run=run).order_by("sequence").values()
        failed, recovered = [persistence.restore_step(row, run_id=run.pk, progress=done) for row in rows]
        self.assertEqual((failed.sequence, failed.result.error_code), (1, "PROVIDER_UNAVAILABLE"))
        self.assertNotIn("private", str(rows[0]["record"]))
        self.assertEqual((recovered.sequence, recovered.result), (2, result))
        self.assertEqual(rows[1]["function_name"], "record_view_observations")
        self.assertEqual(rows[1]["started_at"], pending.retry.retry_at)
        rows[0]["record"]["result"]["error_code"] = "EVIDENCE_UNAVAILABLE"
        with self.assertRaises(ValueError):
            persistence.restore_step(rows[0], run_id=run.pk, progress=done)

    def test_database_rejects_duplicate_and_zero_sequences(self):
        run = self.Run.objects.create(**persistence.run_fields(self.initial))
        done = self.attempt(run, self.initial, view("right"))
        fields = persistence.step_fields(run.pk, self.initial, done)
        for sequence in (1, 0):
            with self.subTest(sequence=sequence), self.assertRaises(IntegrityError), transaction.atomic():
                self.Step.objects.create(**(fields | {"sequence": sequence}))

    def test_rejects_foreign_step_or_inconsistent_record(self):
        run = self.Run.objects.create(**persistence.run_fields(self.initial))
        done = self.attempt(run, self.initial, view("right"))
        row = self.Step.objects.values().get(run=run)
        record = row["record"]
        for change in (
            {"run_id": uuid.uuid4()}, {"sequence": 2}, {"evidence_id": "foreign"}, {"outcome": "FAILED"},
            {"record": record | {"revision_id": "r2"}}, {"sequence": 2, "record": record | {"sequence": 2}},
            {"record": record | {"result": record["result"] | {"observation": "Changed"}}},
            {"record": record | {"step": record["step"] | {"evidence_id": "foreign"}}, "evidence_id": "foreign"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                persistence.restore_step(row | change, run_id=run.pk, progress=done)

    def test_replacement_keeps_original_finding_in_its_own_run(self):
        old = self.Run.objects.create(**persistence.run_fields(self.initial))
        original = self.attempt(old, self.initial, view("right", defects=[SCRATCH]))
        revised = agent.update_presell_evidence(
            original, [guided("right").model_copy(update={"evidence_id": "new"})],
            deal_id="deal", previous_revision_id="r1", revision_id="r2",
        )
        new = self.Run.objects.create(**persistence.run_fields(revised))
        current = self.attempt(new, revised, view("right"))
        self.assertFalse(agent.build_presell_summary(current).findings)
        self.assertEqual(self.Step.objects.get(run=new).sequence, 2)
        row = self.Step.objects.values().get(run=old)
        record = persistence.restore_step(row, run_id=old.pk, progress=self.reload(old, original))
        self.assertEqual(record.result.defects, [SCRATCH])
        with self.assertRaises(ValueError):
            persistence.restore_step(row, run_id=old.pk, progress=current)
