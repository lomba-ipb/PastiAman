from datetime import timedelta
from uuid import uuid4

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.deals.models import ConditionRevision, Deal, DealStatus
from apps.evidence.models import (
    EvidenceContentType, EvidenceKind, EvidencePhoto, EvidenceStage, EvidenceUpload, RevisionEvidence,
)
from integrations.storage import build_evidence_object_key

User = get_user_model()


class EvidenceModelTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(username="seller_ev", email="seller@example.com")
        self.buyer = User.objects.create_user(username="buyer_ev", email="buyer@example.com")
        self.deal = Deal.objects.create(
            seller=self.seller, buyer=self.buyer, created_by=self.seller, status=DealStatus.REVIEWING,
        )
        self.rev1 = ConditionRevision.objects.create(
            deal=self.deal, version=1, item_name="Nike Dunk", created_by=self.seller,
        )
        self.rev2 = ConditionRevision.objects.create(
            deal=self.deal, version=2, item_name="Nike Dunk", created_by=self.seller,
        )

    def _upload(self, *, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", revision=None, uploader=None, **extra):
        uid = uuid4()
        return EvidenceUpload.objects.create(
            id=uid, deal=self.deal, target_revision=revision or self.rev1, uploader=uploader or self.seller,
            stage=stage, kind=kind, angle=angle,
            object_key=extra.pop("object_key", build_evidence_object_key(deal_id=self.deal.id, stage=stage, upload_id=uid)),
            **extra,
        )

    def _photo(self, upload=None, **overrides):
        upload = upload or self._upload(
            stage=overrides.get("stage", EvidenceStage.PRESELL),
            kind=overrides.get("kind", EvidenceKind.GUIDED),
            angle=overrides.get("angle", "front"),
            revision=overrides.get("revision", self.rev1),
            uploader=overrides.get("uploader", self.seller),
        )
        defaults = dict(
            upload=upload, deal=upload.deal, revision=upload.target_revision, uploader=upload.uploader,
            stage=upload.stage, kind=upload.kind, angle=upload.angle, object_key=upload.object_key,
            sha256="a" * 64, content_type=EvidenceContentType.JPEG, size_bytes=1024, width=800, height=600,
        )
        return EvidencePhoto.objects.create(**(defaults | overrides))

    def test_upload_lifecycle_and_constraints(self):
        now = timezone.now()
        up = self._upload(expires_at=now + timedelta(minutes=5))
        self.assertTrue(up.is_pending(now=now))
        self.assertTrue(up.is_expired(now=now + timedelta(minutes=5)))
        for bad in (
            dict(kind=EvidenceKind.GUIDED, angle=None), dict(kind=EvidenceKind.GUIDED, angle=""),
            dict(kind=EvidenceKind.CLOSEUP, angle="front"), dict(kind=EvidenceKind.CLOSEUP, angle=""),
            dict(finalized_at=now, failed_at=now), dict(object_key=up.object_key),
        ):
            with self.subTest(bad=bad), transaction.atomic(), self.assertRaises(IntegrityError):
                self._upload(**bad)

    def test_photo_constraints_and_postsell_supersede_uniqueness(self):
        p1 = self._photo(stage=EvidenceStage.POSTSELL, angle="sole", uploader=self.buyer)
        with transaction.atomic(), self.assertRaises(IntegrityError):
            self._photo(upload=p1.upload, object_key=build_evidence_object_key(deal_id=self.deal.id, stage="POSTSELL", upload_id=uuid4()))
        for bad in (dict(size_bytes=0), dict(width=0), dict(height=0), dict(kind=EvidenceKind.GUIDED, angle=None), dict(kind=EvidenceKind.CLOSEUP, angle="sole")):
            with self.subTest(bad=bad), transaction.atomic(), self.assertRaises(IntegrityError):
                up = self._upload(stage=EvidenceStage.POSTSELL, kind=EvidenceKind.CLOSEUP, angle=None, uploader=self.buyer)
                self._photo(upload=up, **bad)
        with transaction.atomic(), self.assertRaises(IntegrityError):
            self._photo(stage=EvidenceStage.POSTSELL, angle="sole", uploader=self.buyer)  # Duplicate active postsell angle

        p2 = self._photo(stage=EvidenceStage.POSTSELL, angle="sole", uploader=self.buyer, is_active=False)
        p1.is_active, p1.superseded_by = False, p2
        p1.save(update_fields=["is_active", "superseded_by"])
        p2.is_active = True
        p2.save(update_fields=["is_active"])
        for invalid_update in (dict(is_active=True, superseded_by=p2), dict(is_active=False, superseded_by=p1)):
            with transaction.atomic(), self.assertRaises(IntegrityError):
                EvidencePhoto.objects.filter(pk=p1.pk).update(**invalid_update)
        # Multiple active postsell closeups are permitted
        self._photo(stage=EvidenceStage.POSTSELL, kind=EvidenceKind.CLOSEUP, angle=None, uploader=self.buyer)
        self._photo(stage=EvidenceStage.POSTSELL, kind=EvidenceKind.CLOSEUP, angle=None, uploader=self.buyer)

    def test_revision_evidence_carry_forward_and_uniqueness_and_admin(self):
        front = self._photo(angle="front")
        other_front = self._photo(angle="front")
        c1 = self._photo(kind=EvidenceKind.CLOSEUP, angle=None)
        c2 = self._photo(kind=EvidenceKind.CLOSEUP, angle=None)
        RevisionEvidence.objects.create(revision=self.rev1, photo=front, angle="front")
        RevisionEvidence.objects.create(revision=self.rev2, photo=front, angle="front")  # Carry-forward
        RevisionEvidence.objects.create(revision=self.rev1, photo=c1, angle=None)
        RevisionEvidence.objects.create(revision=self.rev1, photo=c2, angle=None)
        for bad in (
            dict(revision=self.rev1, photo=front, angle="front"),
            dict(revision=self.rev1, photo=other_front, angle="front"),
            dict(revision=self.rev1, photo=other_front, angle=""),
        ):
            with self.subTest(bad=bad), transaction.atomic(), self.assertRaises(IntegrityError):
                RevisionEvidence.objects.create(**bad)
        with self.assertRaises(ProtectedError):
            front.delete()
        for model in (EvidenceUpload, EvidencePhoto, RevisionEvidence):
            self.assertIn(model, admin.site._registry)
