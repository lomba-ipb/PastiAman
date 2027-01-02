from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.deals.models import Deal, DealInvitation, DealRole, DealStatus

User = get_user_model()


class DealDraftAndRoomViewTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(username="rani_vw", password="Password123!")
        self.outsider = User.objects.create_user(
            username="outsider_vw", password="Password123!"
        )

    def test_create_requires_login(self):
        response = self.client.get(reverse("deals:create"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_seller_creates_draft_and_opens_private_room(self):
        self.client.force_login(self.rani)
        response = self.client.post(
            reverse("deals:create"),
            {
                "creator_role": DealRole.SELLER,
                "item_name": "Nike Air Force 1 putih",
                "item_size": "42",
                "price": "650000",
                "known_defects": "Lecet ringan di ujung kiri.",
                "shipping_terms": "Ongkir ditanggung pembeli.",
            },
        )
        deal = Deal.objects.get()
        self.assertRedirects(response, reverse("deals:detail", args=[deal.id]))
        self.assertEqual(deal.seller, self.rani)

        room = self.client.get(reverse("deals:detail", args=[deal.id]))
        self.assertContains(room, "Nike Air Force 1 putih")
        self.assertContains(room, "Lecet ringan di ujung kiri.")

    def test_buyer_creates_request_via_buyer_role(self):
        self.client.force_login(self.rani)
        response = self.client.post(
            f"{reverse('deals:create')}?role=buyer",
            {
                "creator_role": DealRole.BUYER,
                "item_name": "Nike AF1 ukuran 42",
                "description": "Boleh lihat foto ujung kiri?",
            },
        )
        deal = Deal.objects.get()
        self.assertRedirects(response, reverse("deals:detail", args=[deal.id]))
        self.assertEqual(deal.buyer, self.rani)
        self.assertIsNone(deal.seller)

    def test_outsider_cannot_access_private_deal_room(self):
        self.client.force_login(self.rani)
        self.client.post(
            reverse("deals:create"),
            {"creator_role": DealRole.SELLER, "item_name": "Sepatu Privat"},
        )
        deal = Deal.objects.get()

        self.client.force_login(self.outsider)
        response = self.client.get(reverse("deals:detail", args=[deal.id]))
        self.assertEqual(response.status_code, 403)

    def test_homepage_lists_user_deals_and_links_to_deal_actions(self):
        self.client.force_login(self.rani)
        self.client.post(
            reverse("deals:create"),
            {
                "creator_role": DealRole.SELLER,
                "item_name": "Jaket Denim Vintage",
                "price": "350000",
            },
        )
        deal = Deal.objects.get()

        home = self.client.get(reverse("homepage"))
        self.assertContains(home, reverse("deals:create"))
        self.assertContains(home, reverse("deals:invite_open"))
        self.assertContains(home, reverse("deals:detail", args=[deal.id]))
        self.assertContains(home, "Jaket Denim Vintage")
        self.assertContains(home, "Rp350.000")

    def test_seller_a5_allows_edit_cancel_and_reapproval_with_active_invite(self):
        self.client.force_login(self.rani)
        self.client.post(
            reverse("deals:create"),
            {"creator_role": DealRole.SELLER, "item_name": "Sepatu v1", "price": "500000"},
        )
        deal = Deal.objects.get()
        detail_url = reverse("deals:detail", args=[deal.id])
        v1 = deal.latest_revision

        self.client.post(
            reverse("deals:approve_revision", args=[deal.id]),
            {"revision_id": v1.pk, "acknowledged_limitations": "on"},
        )
        a5 = self.client.get(detail_url)
        self.assertEqual(a5.context["room_stage"], "a5_invite")
        self.assertContains(a5, "Batalkan draf")
        self.assertContains(a5, "Simpan perubahan sebagai versi baru")

        self.client.post(reverse("deals:issue_invitation", args=[deal.id]))
        invite = DealInvitation.objects.get(deal=deal)

        self.client.post(
            reverse("deals:create_revision", args=[deal.id]),
            {"item_name": "Sepatu v2", "price": "480000"},
        )
        re_review = self.client.get(detail_url)
        self.assertEqual(re_review.context["room_stage"], "a4_review")
        self.assertContains(re_review, "Setujui versi 2")
        self.assertContains(re_review, invite.token)

    def test_buyer_draft_skips_agent_step_and_uses_buyer_copy_with_manage_controls(self):
        self.client.force_login(self.rani)
        resp = self.client.post(
            f"{reverse('deals:create')}?role=buyer",
            {
                "creator_role": DealRole.BUYER,
                "item_name": "Tas Kamera",
                "description": "Minta foto bagian resleting.",
                "action": "check_photo",
            },
        )
        deal = Deal.objects.get()
        detail_url = reverse("deals:detail", args=[deal.id])
        self.assertRedirects(resp, detail_url)

        page = self.client.get(detail_url)
        self.assertEqual(page.context["room_stage"], "a5_invite")
        self.assertContains(page, "Undang penjual")
        self.assertContains(page, "Simpan perubahan permintaan")
        self.assertContains(page, "Batalkan draf")
        self.assertNotContains(page, "Deskripsi untuk iklan")
        self.assertNotContains(page, "Foto tetap pribadi")

        self.client.post(
            reverse("deals:create_revision", args=[deal.id]),
            {"item_name": "Tas Kamera Besar", "description": "Foto resleting dan dalam."},
        )
        deal.refresh_from_db()
        self.assertEqual(deal.latest_revision.version, 2)
        self.assertEqual(deal.latest_revision.item_name, "Tas Kamera Besar")

        self.client.post(reverse("deals:transition", args=[deal.id, "cancel"]))
        deal.refresh_from_db()
        self.assertEqual(deal.status, DealStatus.CANCELLED)

    def test_draft_views_hide_placeholder_agent_step_and_internal_jargon(self):
        self.client.force_login(self.rani)
        create_page = self.client.get(reverse("deals:create"))
        for forbidden in ("Tim 2", "Placeholder", "Periksa foto", "Menunggu integrasi"):
            self.assertNotContains(create_page, forbidden)

        resp = self.client.post(
            reverse("deals:create"),
            {
                "creator_role": DealRole.SELLER,
                "item_name": "Sepatu Bersih",
                "action": "check_photo",
            },
        )
        deal = Deal.objects.get()
        detail_url = reverse("deals:detail", args=[deal.id])
        self.assertRedirects(resp, detail_url)

        agent_attempt = self.client.get(f"{detail_url}?step=agent")
        self.assertEqual(agent_attempt.context["room_stage"], "a4_review")
        for forbidden in ("Aktivitas Agen", "Tim 2", "Placeholder", "modul unggah foto"):
            self.assertNotContains(agent_attempt, forbidden)