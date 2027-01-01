from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.deals.models import Deal, DealRole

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