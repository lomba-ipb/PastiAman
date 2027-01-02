from io import BytesIO
import json
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.deals.models import DealRole, DealStatus
from apps.deals.services import create_deal
from apps.evidence.models import EvidenceKind, EvidencePhoto, EvidenceStage

User = get_user_model()


def _jpeg_bytes(size=(300, 200)):
    buf = BytesIO()
    Image.new("RGB", size, (30, 100, 170)).save(buf, format="JPEG")
    return buf.getvalue()


class EvidenceEndpointTests(TestCase):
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

        self.seller = User.objects.create_user(username="vw_seller", email="s@example.com")
        self.buyer = User.objects.create_user(username="vw_buyer", email="b@example.com")
        self.outsider = User.objects.create_user(username="vw_out", email="o@example.com")
        self.deal, _ = create_deal(actor=self.seller, creator_role=DealRole.SELLER, item_name="Vans Old Skool")
        self.deal.buyer, self.deal.status = self.buyer, DealStatus.REVIEWING
        self.deal.save(update_fields=["buyer", "status"])
        self.other_deal, _ = create_deal(actor=self.outsider, creator_role=DealRole.SELLER, item_name="Other")
        self.prepare_url = reverse("evidence:prepare_upload", args=[self.deal.id])

    def _prepare(self, *, stage=EvidenceStage.PRESELL, kind=EvidenceKind.GUIDED, angle="front", deal=None):
        url = reverse("evidence:prepare_upload", args=[(deal or self.deal).id])
        return self.client.post(
            url, data=json.dumps({"stage": stage, "kind": kind, "angle": angle, "content_type": "image/jpeg"}),
            content_type="application/json",
        )

    def test_full_local_upload_finalize_read_and_remove_flow(self):
        self.client.force_login(self.seller)
        prep = self._prepare(angle="front")
        self.assertEqual(prep.status_code, 201)
        self.assertIn("no-store", prep["Cache-Control"])
        body = prep.json()
        jpeg = _jpeg_bytes((320, 240))

        self.assertEqual(self.client.put(body["upload_url"], data=jpeg, content_type="image/jpeg").status_code, 204)
        self.assertEqual(self.client.put(body["upload_url"], data=jpeg, content_type="image/jpeg").status_code, 409)

        fin = self.client.post(body["finalize_url"])
        self.assertEqual(fin.status_code, 200)
        self.assertIn("no-store", fin["Cache-Control"])
        fin_data = fin.json()
        self.assertEqual((fin_data["width"], fin_data["height"], fin_data["angle"]), (320, 240, "front"))

        self.client.force_login(self.buyer)
        read_redirect = self.client.get(fin_data["photo_url"])
        self.assertEqual(read_redirect.status_code, 302)
        self.assertIn("no-store", read_redirect["Cache-Control"])
        img_resp = self.client.get(read_redirect["Location"])
        self.assertEqual((img_resp.status_code, img_resp["Content-Type"], img_resp["X-Content-Type-Options"]), (200, "image/jpeg", "nosniff"))
        self.assertIn("no-store", img_resp["Cache-Control"])
        self.assertEqual(img_resp.content, jpeg)

        self.client.force_login(self.seller)
        rem_url = reverse("evidence:remove_presell_photo", args=[self.deal.id, fin_data["photo_id"]])
        rem = self.client.post(rem_url, HTTP_ACCEPT="application/json")
        self.assertEqual((rem.status_code, rem.json()["revision_version"]), (200, 1))
        self.assertTrue(EvidencePhoto.objects.filter(pk=fin_data["photo_id"]).exists())

    def test_auth_cross_deal_validation_debug_gate_and_csrf(self):
        self.assertEqual(self._prepare().status_code, 401)
        self.client.force_login(self.seller)
        prep = self._prepare(angle="sole").json()
        self.client.put(prep["upload_url"], data=_jpeg_bytes(), content_type="image/jpeg")
        photo_id = self.client.post(prep["finalize_url"]).json()["photo_id"]
        photo_url = reverse("evidence:photo_read", args=[self.deal.id, photo_id])

        # Anonymous, outsider, buyer-on-presell, and cross-deal checks
        self.client.logout()
        self.assertEqual(self.client.get(photo_url).status_code, 302)
        self.client.force_login(self.outsider)
        self.assertEqual(self._prepare().status_code, 403)
        self.assertEqual(self.client.get(photo_url).status_code, 403)
        self.assertEqual(self.client.get(reverse("evidence:photo_read", args=[self.other_deal.id, photo_id])).status_code, 404)
        self.client.force_login(self.buyer)
        self.assertEqual(self._prepare().status_code, 403)

        # Bad slot & corrupt payload rejected with 400
        self.client.force_login(self.seller)
        self.assertEqual(self._prepare(angle="").status_code, 400)
        bad_prep = self._prepare(angle="back").json()
        self.client.put(bad_prep["upload_url"], data=b"<html>bad</html>", content_type="image/jpeg")
        bad_fin = self.client.post(bad_prep["finalize_url"])
        self.assertEqual((bad_fin.status_code, bad_fin.json()["code"]), (400, "unsupported_format"))

        # DEBUG=False disables local endpoints
        read_loc = self.client.get(photo_url)["Location"]
        with override_settings(DEBUG=False):
            self.assertEqual(self.client.put(bad_prep["upload_url"], data=b"x").status_code, 404)
            self.assertEqual(self.client.get(read_loc).status_code, 404)

        # CSRF enforced on write endpoints
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.seller)
        self.assertEqual(csrf_client.post(self.prepare_url, data={"stage": "PRESELL", "kind": "GUIDED", "angle": "top"}).status_code, 403)
        self.assertEqual(csrf_client.put(bad_prep["upload_url"], data=b"x").status_code, 403)
        self.assertEqual(csrf_client.post(prep["finalize_url"]).status_code, 403)
        self.assertEqual(csrf_client.post(reverse("evidence:remove_presell_photo", args=[self.deal.id, photo_id])).status_code, 403)
