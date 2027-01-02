from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.deals.models import DealInvitation, DealRole, DealStatus
from apps.deals.services import create_deal, issue_invitation

User = get_user_model()


class DealInvitationViewTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(
            username="rani_iv", first_name="Rani", password="Password123!"
        )
        self.bima = User.objects.create_user(
            username="bima_iv", first_name="Bima", password="Password123!"
        )
        self.outsider = User.objects.create_user(
            username="outsider_iv", password="Password123!"
        )
        self.deal, _ = create_deal(
            actor=self.rani,
            creator_role=DealRole.SELLER,
            item_name="Nike Air Force 1 putih",
            known_defects="RAHASIA_LECET_PRIVAT",
        )

    def test_participant_issues_invite_and_outsider_is_forbidden(self):
        self.client.force_login(self.outsider)
        forbidden = self.client.post(
            reverse("deals:issue_invitation", args=[self.deal.id])
        )
        self.assertEqual(forbidden.status_code, 403)

        self.client.force_login(self.rani)
        resp = self.client.post(reverse("deals:issue_invitation", args=[self.deal.id]))
        self.assertRedirects(resp, reverse("deals:detail", args=[self.deal.id]))
        invite = DealInvitation.objects.get(deal=self.deal)

        room = self.client.get(reverse("deals:detail", args=[self.deal.id]))
        self.assertContains(room, invite.token)

    def test_invite_open_extracts_token_from_url_and_preview_hides_private_details(self):
        invite = issue_invitation(deal=self.deal, actor=self.rani)
        full_url = f"https://pastiaman.app/transaksi/undangan/{invite.token}/"

        resp = self.client.post(
            reverse("deals:invite_open"), {"invite_code": full_url}
        )
        self.assertRedirects(
            resp, reverse("deals:invite_detail", args=[invite.token])
        )

        preview = self.client.get(reverse("deals:invite_detail", args=[invite.token]))
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Nike Air Force 1 putih")
        self.assertContains(preview, "Rani")
        self.assertNotContains(preview, "RAHASIA_LECET_PRIVAT")
        self.assertContains(preview, reverse("accounts:login"))

    def test_recipient_accepts_once_and_second_visitor_sees_gone(self):
        invite = issue_invitation(deal=self.deal, actor=self.rani)
        url = reverse("deals:invite_detail", args=[invite.token])

        anon_post = self.client.post(f"{url}?src=wa&ref=1")
        self.assertEqual(anon_post.status_code, 302)
        self.assertEqual(
            anon_post.url,
            f"{reverse('accounts:login')}?{urlencode({'next': f'{url}?src=wa&ref=1'}, safe='/')}",
        )

        self.client.force_login(self.bima)
        accepted = self.client.post(url)
        self.assertRedirects(accepted, reverse("deals:detail", args=[self.deal.id]))

        self.deal.refresh_from_db()
        self.assertEqual(self.deal.buyer, self.bima)
        self.assertEqual(self.deal.status, DealStatus.REVIEWING)

        self.client.force_login(self.outsider)
        used = self.client.get(url)
        self.assertContains(used, "sudah digunakan", status_code=410)

    def test_expired_and_unknown_invitations_show_invalid_state(self):
        invite = issue_invitation(deal=self.deal, actor=self.rani)
        DealInvitation.objects.filter(pk=invite.pk).update(
            expires_at=timezone.now() - timedelta(minutes=5)
        )
        expired = self.client.get(reverse("deals:invite_detail", args=[invite.token]))
        self.assertContains(expired, "batas waktu", status_code=410)

        unknown = self.client.get(
            reverse("deals:invite_detail", args=["kode-tidak-valid"])
        )
        self.assertContains(unknown, "tidak ditemukan", status_code=404)