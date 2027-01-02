from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.deals.models import Approval, DealQuestion, DealRole, DealStatus
from apps.deals.services import accept_invitation, create_deal, issue_invitation

User = get_user_model()

class DealRoomActionViewTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(username="rani_ra", password="Password123!")
        self.bima = User.objects.create_user(username="bima_ra", password="Password123!")
        self.outsider = User.objects.create_user(
            username="outsider_ra", password="Password123!"
        )
        self.deal, self.v1 = create_deal(
            actor=self.rani,
            creator_role=DealRole.SELLER,
            item_name="Nike Air Force 1 putih",
            item_size="42",
            price=Decimal("650000.00"),
            known_defects="Lecet ringan di ujung kiri.",
            shipping_terms="Ongkir ditanggung pembeli.",
        )
        invite = issue_invitation(deal=self.deal, actor=self.rani)
        self.deal = accept_invitation(token=invite.token, actor=self.bima)

    def test_end_to_end_qa_revision_approval_and_delivery_views(self):
        self.client.force_login(self.bima)
        ask_resp = self.client.post(
            reverse("deals:ask_question", args=[self.deal.id]),
            {
                "revision_id": self.v1.pk,
                "photo_label": "Ujung sepatu kiri",
                "question_text": "Lecetnya tembus ke dalam nggak?",
            },
            follow=True,
        )
        self.assertContains(ask_resp, "Pertanyaan berhasil dikirim.")
        question = DealQuestion.objects.get(deal=self.deal)

        self.client.force_login(self.rani)
        ans_resp = self.client.post(
            reverse("deals:answer_question", args=[self.deal.id, question.pk]),
            {
                "answer_text": "Hanya permukaan, detail saya perjelas di versi 2.",
                "with_revision": "1",
                "item_name": "Nike Air Force 1 putih",
                "item_size": "42",
                "price": "650000",
                "known_defects": "Lecet permukaan ujung kiri (tidak sobek).",
                "shipping_terms": "Ongkir ditanggung pembeli.",
            },
            follow=True,
        )
        self.assertContains(ans_resp, "Jawaban berhasil dikirim.")
        v2 = self.deal.latest_revision
        self.assertEqual(v2.version, 2)

        self.client.force_login(self.bima)
        stale = self.client.post(
            reverse("deals:approve_revision", args=[self.deal.id]),
            {"revision_id": self.v1.pk, "acknowledged_limitations": "on"},
            follow=True,
        )
        self.assertContains(stale, "sudah tergantikan")

        unchecked = self.client.post(
            reverse("deals:approve_revision", args=[self.deal.id]),
            {"revision_id": v2.pk},
            follow=True,
        )
        self.assertContains(unchecked, "Centang pernyataan")

        self.client.post(
            reverse("deals:approve_revision", args=[self.deal.id]),
            {"revision_id": v2.pk, "acknowledged_limitations": "on"},
        )
        self.client.force_login(self.rani)
        self.client.post(
            reverse("deals:approve_revision", args=[self.deal.id]),
            {"revision_id": v2.pk, "acknowledged_limitations": "on"},
        )
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.AGREED)

        self.client.post(reverse("deals:transition", args=[self.deal.id, "ship"]))
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.SHIPPED)
        self.assertEqual(self.deal.locked_revision, v2)

        self.client.force_login(self.bima)
        self.client.post(reverse("deals:transition", args=[self.deal.id, "deliver"]))
        self.client.post(reverse("deals:transition", args=[self.deal.id, "complete"]))
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.COMPLETED)

    def test_revision_cancel_and_permission_guards(self):
        self.client.force_login(self.bima)
        buyer_rev = self.client.post(
            reverse("deals:create_revision", args=[self.deal.id]),
            {"item_name": "Diubah pembeli"},
        )
        self.assertEqual(buyer_rev.status_code, 403)
        buyer_invalid_rev = self.client.post(
            reverse("deals:create_revision", args=[self.deal.id]),
            {},
        )
        self.assertEqual(buyer_invalid_rev.status_code, 403)

        self.client.force_login(self.rani)
        rev_resp = self.client.post(
            reverse("deals:create_revision", args=[self.deal.id]),
            {"item_name": "Nike AF1 revisi harga", "price": "620000"},
            follow=True,
        )
        self.assertContains(rev_resp, "Versi 2 berhasil disimpan.")

        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.post(
                reverse("deals:ask_question", args=[self.deal.id]),
                {"question_text": "Halo?"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("deals:transition", args=[self.deal.id, "cancel"])
            ).status_code,
            403,
        )

        self.client.force_login(self.bima)
        unknown = self.client.post(
            reverse("deals:transition", args=[self.deal.id, "aksi-ngawur"])
        )
        self.assertEqual(unknown.status_code, 404)

        cancel_resp = self.client.post(
            reverse("deals:transition", args=[self.deal.id, "cancel"]), follow=True
        )
        self.assertContains(cancel_resp, "Transaksi berhasil dibatalkan.")
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.CANCELLED)

    def test_room_renders_role_specific_controls_across_states(self):
        url = reverse("deals:detail", args=[self.deal.id])

        self.client.force_login(self.bima)
        buyer_room = self.client.get(url)
        self.assertContains(buyer_room, "Kirim pertanyaan")
        self.assertContains(buyer_room, "Setujui Versi 1")
        self.assertNotContains(buyer_room, "Perbarui kondisi / buat versi baru")

        self.client.force_login(self.rani)
        seller_room = self.client.get(url)
        self.assertContains(seller_room, "Perbarui kondisi / buat versi baru")
        self.assertContains(seller_room, "Batalkan transaksi")

    def test_missing_malformed_and_cross_deal_revision_id_are_rejected(self):
        other_deal, other_v1 = create_deal(
            actor=self.outsider,
            creator_role=DealRole.SELLER,
            item_name="Barang Lain",
        )
        self.assertNotEqual(other_deal.pk, self.deal.pk)

        self.client.force_login(self.bima)
        ask_url = reverse("deals:ask_question", args=[self.deal.id])
        approve_url = reverse("deals:approve_revision", args=[self.deal.id])

        for bad_value in (None, "", "   ", "abc", "0", "-5", "999999999999999999999"):
            ask_data = {"question_text": "Masih ada box?"}
            approve_data = {"acknowledged_limitations": "on"}
            if bad_value is not None:
                ask_data["revision_id"] = bad_value
                approve_data["revision_id"] = bad_value

            ask_resp = self.client.post(ask_url, ask_data, follow=True)
            self.assertEqual(ask_resp.status_code, 200)
            self.assertContains(ask_resp, "Versi kondisi tidak valid.")

            app_resp = self.client.post(approve_url, approve_data, follow=True)
            self.assertEqual(app_resp.status_code, 200)
            self.assertContains(app_resp, "Versi kondisi tidak valid.")

        self.assertEqual(
            self.client.post(
                ask_url, {"revision_id": other_v1.pk, "question_text": "Lintas transaksi"}
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                approve_url,
                {"revision_id": other_v1.pk, "acknowledged_limitations": "on"},
            ).status_code,
            404,
        )
        self.assertEqual(DealQuestion.objects.filter(deal=self.deal).count(), 0)
        self.assertEqual(Approval.objects.filter(revision__deal=self.deal).count(), 0)

    def test_answer_form_and_endpoint_are_blocked_when_deal_not_reviewing(self):
        self.client.force_login(self.bima)
        self.client.post(
            reverse("deals:ask_question", args=[self.deal.id]),
            {"revision_id": self.v1.pk, "question_text": "Ada tali cadangan?"},
        )
        question = DealQuestion.objects.get(deal=self.deal)

        self.client.force_login(self.rani)
        reviewing_room = self.client.get(reverse("deals:detail", args=[self.deal.id]))
        self.assertContains(reviewing_room, "Kirim jawaban")

        self.client.post(reverse("deals:transition", args=[self.deal.id, "cancel"]))
        cancelled_room = self.client.get(reverse("deals:detail", args=[self.deal.id]))
        self.assertNotContains(cancelled_room, "Kirim jawaban")

        rejected = self.client.post(
            reverse("deals:answer_question", args=[self.deal.id, question.pk]),
            {"answer_text": "Ada tali cadangan"},
            follow=True,
        )
        self.assertContains(rejected, "hanya bisa dijawab saat tahap peninjauan")
        question.refresh_from_db()
        self.assertFalse(question.is_answered)

    def test_cross_deal_question_id_returns_404(self):
        other_deal, other_v1 = create_deal(
            actor=self.outsider, creator_role=DealRole.SELLER, item_name="Barang Lain"
        )
        other_inv = issue_invitation(deal=other_deal, actor=self.outsider)
        other_deal = accept_invitation(token=other_inv.token, actor=self.bima)
        other_q = DealQuestion.objects.create(
            deal=other_deal,
            revision=other_v1,
            asked_by=self.bima,
            question_text="Ada kartu garansi?",
        )

        self.client.force_login(self.rani)
        resp = self.client.post(
            reverse("deals:answer_question", args=[self.deal.id, other_q.pk]),
            {"answer_text": "Jawaban lintas transaksi"},
        )
        self.assertEqual(resp.status_code, 404)
        other_q.refresh_from_db()
        self.assertFalse(other_q.is_answered)