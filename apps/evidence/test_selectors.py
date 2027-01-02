from datetime import datetime, timedelta, timezone as dt_timezone
from io import BytesIO
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from apps.deals.models import DealRole, DealStatus
from apps.deals.services import approve_revision, create_deal, mark_delivered, mark_shipped
from apps.evidence.models import EvidenceKind, EvidenceStage
from apps.evidence.permissions import EvidenceNotFoundError, EvidencePermissionError
from apps.evidence.selectors import (
    get_authorized_photo_url,
    get_delivery_comparison_slots,
    get_postsell_evidence_slots,
    get_presell_evidence_slots,
    list_postsell_evidence_descriptors,
    list_presell_evidence_descriptors,
    read_authorized_photo_bytes,
)
from apps.evidence.services import finalize_upload, request_upload
from integrations.storage import EvidenceObjectNotFound, PresignedUrl

User = get_user_model()


def _jpeg_bytes(color=(10, 60, 120)):
    buf = BytesIO()
    Image.new("RGB", (240, 180), color).save(buf, format="JPEG")
    return buf.getvalue()


class FakeReadWriteStorage:
    def __init__(self):
        self.objects, self.read_calls, self.url_calls = {}, [], []

    def create_upload_url(self, object_key, *, content_type=None, expires_in=300, now=None):
        return PresignedUrl(
            url=f"https://storage.test/put/{object_key}", method="PUT", object_key=object_key,
            expires_at=(now or timezone.now()) + timedelta(seconds=expires_in),
        )

    def create_read_url(self, object_key, *, expires_in=120, now=None):
        self.url_calls.append((object_key, expires_in))
        return PresignedUrl(
            url=f"https://storage.test/get/{object_key}?sig=ok", method="GET", object_key=object_key,
            expires_at=(now or timezone.now()) + timedelta(seconds=expires_in),
        )

    def read_bytes(self, object_key, *, max_bytes=10 * 1024 * 1024):
        self.read_calls.append(object_key)
        if object_key not in self.objects:
            raise EvidenceObjectNotFound("missing")
        return self.objects[object_key]

    def delete_object(self, object_key):
        self.objects.pop(object_key, None)


class EvidenceSelectorTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(username="sel_seller", email="s@example.com")
        self.buyer = User.objects.create_user(username="sel_buyer", email="b@example.com")
        self.outsider = User.objects.create_user(username="sel_out", email="o@example.com")
        self.deal, self.rev1 = create_deal(actor=self.seller, creator_role=DealRole.SELLER, item_name="NB 550")
        self.deal.buyer, self.deal.status = self.buyer, DealStatus.REVIEWING
        self.deal.save(update_fields=["buyer", "status"])
        self.other_deal, self.other_rev = create_deal(actor=self.outsider, creator_role=DealRole.SELLER, item_name="Other")
        self.storage = FakeReadWriteStorage()

    def _add_photo(self, *, deal=None, actor=None, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", payload=None):
        deal, actor = deal or self.deal, actor or self.seller
        t = request_upload(deal=deal, actor=actor, stage=stage, kind=kind, angle=angle, storage=self.storage)
        raw = payload if payload is not None else _jpeg_bytes()
        self.storage.objects[t.upload.object_key] = raw
        photo = finalize_upload(deal=deal, upload_id=t.upload.id, actor=actor, storage=self.storage)
        self.storage.read_calls.clear()
        return photo, raw

    def test_authorized_url_and_bytes_block_outsiders_and_cross_deal_photos(self):
        photo, raw = self._add_photo(angle="front")
        other_photo, _ = self._add_photo(deal=self.other_deal, actor=self.outsider, angle="front")
        now = datetime(2027, 1, 2, 14, 0, tzinfo=dt_timezone.utc)

        for actor in (self.seller, self.buyer):
            signed = get_authorized_photo_url(deal=self.deal, photo_id=photo.id, actor=actor, expires_in=90, storage=self.storage, now=now)
            self.assertEqual((signed.method, signed.object_key, signed.expires_at), ("GET", photo.object_key, now + timedelta(seconds=90)))
            self.assertEqual(read_authorized_photo_bytes(deal=self.deal, photo_id=photo.id, actor=actor, storage=self.storage), raw)

        self.storage.url_calls.clear()
        self.storage.read_calls.clear()
        for bad_actor in (AnonymousUser(), self.outsider):
            with self.assertRaises(EvidencePermissionError):
                get_authorized_photo_url(deal=self.deal, photo_id=photo.id, actor=bad_actor, storage=self.storage)
            with self.assertRaises(EvidencePermissionError):
                read_authorized_photo_bytes(deal=self.deal, photo_id=photo.id, actor=bad_actor, storage=self.storage)
        for bad_id in (other_photo.id, uuid4(), "not-a-uuid"):
            with self.assertRaises(EvidenceNotFoundError):
                get_authorized_photo_url(deal=self.deal, photo_id=bad_id, actor=self.buyer, storage=self.storage)
            with self.assertRaises(EvidenceNotFoundError):
                read_authorized_photo_bytes(deal=self.deal, photo_id=bad_id, actor=self.buyer, storage=self.storage)
        self.assertEqual((self.storage.url_calls, self.storage.read_calls), ([], []))

    def test_presell_postsell_comparison_slots_and_inspection_descriptors(self):
        sole_pre, _ = self._add_photo(angle="sole")
        front_pre, _ = self._add_photo(angle="front")
        closeup_pre, _ = self._add_photo(kind=EvidenceKind.CLOSEUP, angle=None)

        pre = get_presell_evidence_slots(deal=self.deal, revision=self.rev1, actor=self.buyer)
        self.assertEqual((pre.covered_count, pre.required_count, pre.is_complete), (2, 6, False))
        self.assertEqual(pre.missing_angles, ("back", "left", "right", "top"))
        self.assertEqual([p.id for p in pre.closeups], [closeup_pre.id])
        with self.assertRaises(EvidenceNotFoundError):
            get_presell_evidence_slots(deal=self.deal, revision=self.other_rev, actor=self.buyer)

        pre_desc = list_presell_evidence_descriptors(deal=self.deal, revision=self.rev1, actor=self.seller)
        self.assertEqual([d.to_inspection_dict() for d in pre_desc], [
            {"evidence_id": str(front_pre.id), "kind": "GUIDED", "angle": "front"},
            {"evidence_id": str(sole_pre.id), "kind": "GUIDED", "angle": "sole"},
            {"evidence_id": str(closeup_pre.id), "kind": "CLOSEUP", "angle": None},
        ])

        # Pre-shipping postsell snapshot is empty
        self.assertEqual(get_postsell_evidence_slots(deal=self.deal, actor=self.buyer).covered_count, 0)

        approve_revision(deal=self.deal, revision=self.rev1, actor=self.seller, acknowledged_limitations=True)
        approve_revision(deal=self.deal, revision=self.rev1, actor=self.buyer, acknowledged_limitations=True)
        mark_shipped(deal=self.deal, actor=self.seller)
        mark_delivered(deal=self.deal, actor=self.buyer)
        self.deal.refresh_from_db()

        old_post, _ = self._add_photo(actor=self.buyer, stage=EvidenceStage.POSTSELL, angle="sole")
        new_post, _ = self._add_photo(actor=self.buyer, stage=EvidenceStage.POSTSELL, angle="sole")
        post_closeup, _ = self._add_photo(actor=self.buyer, stage=EvidenceStage.POSTSELL, kind=EvidenceKind.CLOSEUP, angle=None)

        post_desc = list_postsell_evidence_descriptors(deal=self.deal, actor=self.seller)
        self.assertEqual([d.to_comparison_dict() for d in post_desc], [
            {"evidence_id": str(new_post.id), "stage": "POSTSELL", "kind": "GUIDED", "angle": "sole"},
            {"evidence_id": str(post_closeup.id), "stage": "POSTSELL", "kind": "CLOSEUP", "angle": None},
        ])
        self.assertNotIn(str(old_post.id), [d.evidence_id for d in post_desc])

        pairs = {slot.spec.code: slot for slot in get_delivery_comparison_slots(deal=self.deal, actor=self.buyer)}
        self.assertEqual((pairs["sole"].presell_photo.id, pairs["sole"].postsell_photo.id), (sole_pre.id, new_post.id))
        self.assertEqual((pairs["front"].presell_photo.id, pairs["front"].postsell_photo), (front_pre.id, None))
