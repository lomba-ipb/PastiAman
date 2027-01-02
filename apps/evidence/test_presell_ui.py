from io import BytesIO
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.deals.models import DealRole, DealStatus
from apps.deals.services import approve_revision, create_deal, mark_shipped
from apps.evidence.models import EvidenceKind, EvidenceStage
from apps.evidence.services import finalize_upload, request_upload
from integrations.storage import get_evidence_storage

User = get_user_model()


def _jpeg_bytes():
    buf = BytesIO()
    Image.new("RGB", (320, 240), (35, 95, 165)).save(buf, format="JPEG")
    return buf.getvalue()


class PresellEvidenceUITests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(
            DEBUG=True, MEDIA_ROOT=self.tmp.name,
            SUPABASE_S3_ENDPOINT_URL="", SUPABASE_S3_REGION="",
            SUPABASE_S3_ACCESS_KEY_ID="", SUPABASE_S3_SECRET_ACCESS_KEY="",
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

        self.seller = User.objects.create_user(username="ui_seller", email="s@example.com")
        self.buyer = User.objects.create_user(username="ui_buyer", email="b@example.com")
        self.outsider = User.objects.create_user(username="ui_out", email="o@example.com")
        self.deal, self.rev1 = create_deal(actor=self.seller, creator_role=DealRole.SELLER, item_name="Air Force 1")
        self.detail_url = reverse("deals:detail", args=[self.deal.id])

    def _add_presell_photo(self, *, kind=EvidenceKind.GUIDED, angle="front"):
        storage = get_evidence_storage()
        ticket = request_upload(deal=self.deal, actor=self.seller, stage=EvidenceStage.PRESELL, kind=kind, angle=angle, storage=storage)
        storage.write_bytes(ticket.upload.object_key, _jpeg_bytes())
        return finalize_upload(deal=self.deal, upload_id=ticket.upload.id, actor=self.seller, storage=storage)

    def test_draft_review_and_invite_render_guided_capture_and_private_photo_urls(self):
        self.client.force_login(self.seller)
        empty = self.client.get(self.detail_url)
        self.assertEqual(empty.context["room_stage"], "a4_review")
        self.assertContains(empty, "Foto kondisi barang")
        self.assertContains(empty, reverse("evidence:prepare_upload", args=[self.deal.id]))
        for label in ("Tampak depan", "Tampak belakang", "Sisi kiri", "Sisi kanan", "Tampak atas", "Sol sepatu", "Tambah detail"):
            self.assertContains(empty, label)

        photo = self._add_presell_photo(angle="front")
        photo_url = reverse("evidence:photo_read", args=[self.deal.id, photo.id])
        filled = self.client.get(self.detail_url)
        self.assertContains(filled, photo_url)
        self.assertContains(filled, "1/6 sudut foto tersimpan")
        self.assertNotContains(filled, "/object/public/evidence/")

        approve_revision(deal=self.deal, revision=self.rev1, actor=self.seller, acknowledged_limitations=True)
        invite_page = self.client.get(self.detail_url)
        self.assertEqual(invite_page.context["room_stage"], "a5_invite")
        self.assertContains(invite_page, photo_url)

    def test_room_roles_auto_revision_warning_and_readonly_after_shipped(self):
        photo = self._add_presell_photo(angle="sole")
        photo_url = reverse("evidence:photo_read", args=[self.deal.id, photo.id])
        self.deal.buyer, self.deal.status = self.buyer, DealStatus.REVIEWING
        self.deal.save(update_fields=["buyer", "status"])

        self.client.force_login(self.buyer)
        buyer_room = self.client.get(self.detail_url)
        self.assertContains(buyer_room, photo_url)
        self.assertNotContains(buyer_room, "Tambah detail")
        self.assertNotContains(buyer_room, reverse("evidence:remove_presell_photo", args=[self.deal.id, photo.id]))

        approve_revision(deal=self.deal, revision=self.rev1, actor=self.buyer, acknowledged_limitations=True)
        self.client.force_login(self.seller)
        seller_room = self.client.get(self.detail_url)
        self.assertContains(seller_room, "Versi 2 akan dibuat")
        self.assertContains(seller_room, reverse("evidence:remove_presell_photo", args=[self.deal.id, photo.id]))

        approve_revision(deal=self.deal, revision=self.rev1, actor=self.seller, acknowledged_limitations=True)
        mark_shipped(deal=self.deal, actor=self.seller)
        shipped_room = self.client.get(self.detail_url)
        self.assertContains(shipped_room, photo_url)
        self.assertNotContains(shipped_room, "Tambah detail")
        self.assertNotContains(shipped_room, "Ganti foto")

        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.detail_url).status_code, 403)
