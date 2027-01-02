from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from apps.deals.models import DealRole, DealStatus
from apps.deals.services import (
    approve_revision, ask_question, create_deal, create_revision, mark_delivered, mark_shipped,
)
from apps.evidence.models import EvidenceKind, EvidencePhoto, EvidenceStage, RevisionEvidence
from apps.evidence.permissions import EvidenceNotFoundError, EvidencePermissionError, EvidenceStateError
from apps.evidence.services import finalize_upload, remove_presell_photo, request_upload
from apps.evidence.validation import EvidenceValidationError
from integrations.storage import EvidenceObjectNotFound, EvidenceObjectTooLarge, PresignedUrl

User = get_user_model()


def _jpeg_bytes(size=(320, 240)):
    buf = BytesIO()
    Image.new("RGB", size, (20, 80, 140)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeEvidenceStorage:
    def __init__(self):
        self.objects, self.deleted = {}, []

    def create_upload_url(self, object_key, *, content_type=None, expires_in=300, now=None):
        return PresignedUrl(
            url=f"https://storage.test/put/{object_key}", method="PUT", object_key=object_key,
            expires_at=(now or timezone.now()) + timedelta(seconds=expires_in),
            headers={"Content-Type": content_type} if content_type else {},
        )

    def read_bytes(self, object_key, *, max_bytes=10 * 1024 * 1024):
        if object_key not in self.objects:
            raise EvidenceObjectNotFound("missing")
        data = self.objects[object_key]
        if len(data) > max_bytes:
            raise EvidenceObjectTooLarge("too large")
        return data

    def delete_object(self, object_key):
        self.deleted.append(object_key)
        self.objects.pop(object_key, None)


class EvidenceWriteServiceTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(username="ev_seller", email="s@example.com")
        self.buyer = User.objects.create_user(username="ev_buyer", email="b@example.com")
        self.outsider = User.objects.create_user(username="ev_out", email="o@example.com")
        self.deal, self.rev1 = create_deal(actor=self.seller, creator_role=DealRole.SELLER, item_name="Air Max 90")
        self.deal.buyer, self.deal.status = self.buyer, DealStatus.REVIEWING
        self.deal.save(update_fields=["buyer", "status"])
        self.other_deal, _ = create_deal(actor=self.outsider, creator_role=DealRole.SELLER, item_name="Other Shoe")
        self.storage = FakeEvidenceStorage()

    def _upload_and_finalize(self, *, deal=None, actor=None, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", payload=None):
        deal, actor = deal or self.deal, actor or self.seller
        t = request_upload(deal=deal, actor=actor, stage=stage, kind=kind, angle=angle, content_type="image/jpeg", storage=self.storage)
        self.storage.objects[t.upload.object_key] = payload if payload is not None else _jpeg_bytes()
        return t, finalize_upload(deal=deal, upload_id=t.upload.id, actor=actor, storage=self.storage)

    def test_auth_role_state_and_cross_deal_guards(self):
        for actor, stage, exc in (
            (self.outsider, EvidenceStage.PRESELL, EvidencePermissionError),
            (self.buyer, EvidenceStage.PRESELL, EvidencePermissionError),
            (self.seller, EvidenceStage.POSTSELL, EvidencePermissionError),
            (self.buyer, EvidenceStage.POSTSELL, EvidenceStateError),
        ):
            with self.subTest(actor=actor.username, stage=stage), self.assertRaises(exc):
                request_upload(deal=self.deal, actor=actor, stage=stage, kind=EvidenceKind.GUIDED, angle="front", storage=self.storage)

        t = request_upload(deal=self.deal, actor=self.seller, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", storage=self.storage)
        self.storage.objects[t.upload.object_key] = _jpeg_bytes()
        with self.assertRaises(EvidenceNotFoundError):
            finalize_upload(deal=self.other_deal, upload_id=t.upload.id, actor=self.outsider, storage=self.storage)
        with self.assertRaises(EvidencePermissionError):
            finalize_upload(deal=self.deal, upload_id=t.upload.id, actor=self.buyer, storage=self.storage)
        self.deal.status = DealStatus.CANCELLED
        self.deal.save(update_fields=["status"])
        with self.assertRaises(EvidenceStateError):
            finalize_upload(deal=self.deal, upload_id=t.upload.id, actor=self.seller, storage=self.storage)

    def test_validation_expiry_missing_cleanup_and_idempotent_finalize(self):
        now = timezone.now()
        t_miss = request_upload(deal=self.deal, actor=self.seller, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", storage=self.storage, now=now)
        with self.assertRaises(EvidenceStateError):
            finalize_upload(deal=self.deal, upload_id=t_miss.upload.id, actor=self.seller, storage=self.storage, now=now)
        with self.assertRaises(EvidenceStateError):
            finalize_upload(deal=self.deal, upload_id=t_miss.upload.id, actor=self.seller, storage=self.storage, now=now + timedelta(minutes=6))

        t_bad = request_upload(deal=self.deal, actor=self.seller, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", storage=self.storage)
        self.storage.objects[t_bad.upload.object_key] = b"<html>fake</html>"
        with self.assertRaises(EvidenceValidationError) as ctx:
            finalize_upload(deal=self.deal, upload_id=t_bad.upload.id, actor=self.seller, storage=self.storage)
        self.assertEqual(ctx.exception.code, "unsupported_format")
        self.assertIn(t_bad.upload.object_key, self.storage.deleted)
        t_bad.upload.refresh_from_db()
        self.assertTrue(t_bad.upload.is_failed())
        with self.assertRaises(EvidenceStateError):
            finalize_upload(deal=self.deal, upload_id=t_bad.upload.id, actor=self.seller, storage=self.storage)

        t_ok, photo = self._upload_and_finalize(angle="front")
        self.assertEqual(finalize_upload(deal=self.deal, upload_id=t_ok.upload.id, actor=self.seller, storage=self.storage).pk, photo.pk)
        self.assertEqual(EvidencePhoto.objects.count(), 1)

    def test_presell_revision_minting_carry_forward_and_remove(self):
        _, front1 = self._upload_and_finalize(angle="front")
        _, sole1 = self._upload_and_finalize(angle="sole")
        self.assertEqual(self.deal.revisions.count(), 1)

        rev2 = create_revision(deal=self.deal, actor=self.seller, item_name="Air Max 90 OG")
        self.assertEqual(set(RevisionEvidence.objects.filter(revision=rev2).values_list("photo_id", flat=True)), {front1.id, sole1.id})

        approve_revision(deal=self.deal, revision=rev2, actor=self.seller, acknowledged_limitations=True)
        approve_revision(deal=self.deal, revision=rev2, actor=self.buyer, acknowledged_limitations=True)
        _, front2 = self._upload_and_finalize(angle="front")
        self.deal.refresh_from_db()
        rev3 = self.deal.latest_revision
        self.assertEqual((self.deal.status, rev3.version, rev3.approvals.count()), (DealStatus.REVIEWING, 3, 0))
        self.assertEqual(set(RevisionEvidence.objects.filter(revision=rev2).values_list("photo_id", flat=True)), {front1.id, sole1.id})
        self.assertEqual(set(RevisionEvidence.objects.filter(revision=rev3).values_list("photo_id", flat=True)), {front2.id, sole1.id})

        ask_question(deal=self.deal, revision=rev3, actor=self.buyer, question_text="Sol masih tebal?")
        rev4 = remove_presell_photo(deal=self.deal, photo_id=sole1.id, actor=self.seller)
        self.assertEqual(rev4.version, 4)
        self.assertEqual(list(RevisionEvidence.objects.filter(revision=rev4).values_list("photo_id", flat=True)), [front2.id])
        self.assertTrue(EvidencePhoto.objects.filter(pk=sole1.id).exists())

    def test_postsell_retakes_supersede_without_altering_presell(self):
        _, pre = self._upload_and_finalize(angle="sole")
        approve_revision(deal=self.deal, revision=self.rev1, actor=self.seller, acknowledged_limitations=True)
        approve_revision(deal=self.deal, revision=self.rev1, actor=self.buyer, acknowledged_limitations=True)
        mark_shipped(deal=self.deal, actor=self.seller)
        mark_delivered(deal=self.deal, actor=self.buyer)
        self.deal.refresh_from_db()

        _, p1 = self._upload_and_finalize(actor=self.buyer, stage=EvidenceStage.POSTSELL, angle="sole")
        _, p2 = self._upload_and_finalize(actor=self.buyer, stage=EvidenceStage.POSTSELL, angle="sole")
        p1.refresh_from_db()
        self.assertEqual((p1.is_active, p1.superseded_by_id, p2.is_active), (False, p2.id, True))
        self.assertEqual(self.deal.revisions.count(), 1)
        self.assertEqual(list(RevisionEvidence.objects.filter(revision=self.rev1).values_list("photo_id", flat=True)), [pre.id])
