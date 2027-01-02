from io import BytesIO
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.deals.models import DealRole, DealStatus
from apps.deals.services import approve_revision, confirm_item_matches, create_deal, mark_delivered, mark_shipped
from apps.evidence.models import EvidenceKind, EvidenceStage
from apps.evidence.services import finalize_upload, request_upload
from integrations.storage import get_evidence_storage

User = get_user_model()


def _jpeg_bytes(color=(30, 90, 150)):
    buf = BytesIO()
    Image.new("RGB", (320, 240), color).save(buf, format="JPEG")
    return buf.getvalue()


class PostsellEvidenceUITests(TestCase):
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

        self.seller = User.objects.create_user(username="ps_seller", email="s@example.com")
        self.buyer = User.objects.create_user(username="ps_buyer", email="b@example.com")
        self.deal, self.rev1 = create_deal(actor=self.seller, creator_role=DealRole.SELLER, item_name="Jordan 1 Low")
        self.deal.buyer, self.deal.status = self.buyer, DealStatus.REVIEWING
        self.deal.save(update_fields=["buyer", "status"])
        self.detail_url = reverse("deals:detail", args=[self.deal.id])

    def _upload(self, *, actor, stage, kind=EvidenceKind.GUIDED, angle="sole"):
        storage = get_evidence_storage()
        t = request_upload(deal=self.deal, actor=actor, stage=stage, kind=kind, angle=angle, storage=storage)
        storage.write_bytes(t.upload.object_key, _jpeg_bytes())
        return finalize_upload(deal=self.deal, upload_id=t.upload.id, actor=actor, storage=storage)

    def test_delivered_room_shows_side_by_side_capture_for_buyer_and_readonly_for_seller_and_completed(self):
        pre_sole = self._upload(actor=self.seller, stage=EvidenceStage.PRESELL, angle="sole")
        approve_revision(deal=self.deal, revision=self.rev1, actor=self.seller, acknowledged_limitations=True)
        approve_revision(deal=self.deal, revision=self.rev1, actor=self.buyer, acknowledged_limitations=True)
        mark_shipped(deal=self.deal, actor=self.seller)

        # Before DELIVERED, postsell section is hidden
        self.client.force_login(self.buyer)
        shipped = self.client.get(self.detail_url)
        self.assertNotContains(shipped, "Cek kondisi saat barang diterima")

        mark_delivered(deal=self.deal, actor=self.buyer)
        self.deal.refresh_from_db()
        delivered_buyer = self.client.get(self.detail_url)
        self.assertContains(delivered_buyer, "Cek kondisi saat barang diterima")
        self.assertContains(delivered_buyer, "Acuan · Versi 1")
        self.assertContains(delivered_buyer, reverse("evidence:photo_read", args=[self.deal.id, pre_sole.id]))
        self.assertContains(delivered_buyer, "Ambil foto")
        self.assertContains(delivered_buyer, "Unggah foto penerimaan Sol sepatu")

        # Retaking sole replaces active delivery photo in UI while keeping presell intact
        old_post = self._upload(actor=self.buyer, stage=EvidenceStage.POSTSELL, angle="sole")
        new_post = self._upload(actor=self.buyer, stage=EvidenceStage.POSTSELL, angle="sole")
        updated_buyer = self.client.get(self.detail_url)
        self.assertContains(updated_buyer, reverse("evidence:photo_read", args=[self.deal.id, new_post.id]))
        self.assertNotContains(updated_buyer, reverse("evidence:photo_read", args=[self.deal.id, old_post.id]))
        self.assertContains(updated_buyer, "Foto ulang")

        # Seller views comparison read-only (no buyer upload controls)
        self.client.force_login(self.seller)
        seller_view = self.client.get(self.detail_url)
        self.assertContains(seller_view, "Foto perbandingan saat diterima")
        self.assertContains(seller_view, reverse("evidence:photo_read", args=[self.deal.id, new_post.id]))
        self.assertNotContains(seller_view, "Unggah foto penerimaan")

        # After COMPLETED, buyer also sees read-only comparison
        confirm_item_matches(deal=self.deal, actor=self.buyer)
        self.client.force_login(self.buyer)
        completed_view = self.client.get(self.detail_url)
        self.assertContains(completed_view, reverse("evidence:photo_read", args=[self.deal.id, new_post.id]))
        self.assertNotContains(completed_view, "Unggah foto penerimaan")
