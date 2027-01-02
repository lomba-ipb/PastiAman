from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.query import QuerySet
from django.test import TestCase

from apps.deals.models import Deal, DealQuestion, DealRole, DealStatus
from apps.deals.permissions import DealPermissionError, DealStateError
from apps.deals.services import (
    accept_invitation,
    answer_question,
    approve_revision,
    ask_question,
    cancel_deal,
    confirm_item_matches,
    create_deal,
    create_revision,
    issue_invitation,
    mark_delivered,
    mark_shipped,
)

User = get_user_model()


class DealWorkflowServiceTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(username="rani_wf", password="Password123!")
        self.bima = User.objects.create_user(username="bima_wf", password="Password123!")
        self.outsider = User.objects.create_user(
            username="outsider_wf", password="Password123!"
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

    def _join_bima(self):
        invite = issue_invitation(deal=self.deal, actor=self.rani)
        self.deal = accept_invitation(token=invite.token, actor=self.bima)

    def test_full_flow_qa_revision_approval_shipping_and_completion(self):
        approve_revision(deal=self.deal, revision=self.v1, actor=self.rani)
        self._join_bima()

        q = ask_question(
            deal=self.deal,
            revision=self.v1,
            actor=self.bima,
            photo_label="Ujung sepatu kiri",
            question_text="Lecetnya sampai sobek nggak?",
        )
        with self.assertRaises(DealStateError):
            approve_revision(deal=self.deal, revision=self.v1, actor=self.bima)

        answered = answer_question(
            question=q,
            actor=self.rani,
            answer_text="Tidak sobek, hanya di permukaan. Ini versi 2.",
            new_revision_data={
                "item_name": "Nike Air Force 1 putih",
                "item_size": "42",
                "price": Decimal("650000.00"),
                "known_defects": "Lecet permukaan di ujung kiri (foto dekat).",
                "shipping_terms": "Ongkir ditanggung pembeli.",
            },
        )
        v2 = answered.resulting_revision
        self.assertEqual(v2.version, 2)

        with self.assertRaises(DealStateError):
            approve_revision(deal=self.deal, revision=self.v1, actor=self.bima)

        approve_revision(deal=self.deal, revision=v2, actor=self.rani)
        approve_revision(deal=self.deal, revision=v2, actor=self.bima)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.AGREED)

        mark_shipped(deal=self.deal, actor=self.rani)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.SHIPPED)
        self.assertEqual(self.deal.locked_revision, v2)

        mark_delivered(deal=self.deal, actor=self.bima)
        confirm_item_matches(deal=self.deal, actor=self.bima)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.COMPLETED)
        self.assertIsNotNone(self.deal.completed_at)

    def test_revision_after_agreement_requires_fresh_approvals(self):
        self._join_bima()
        approve_revision(deal=self.deal, revision=self.v1, actor=self.rani)
        approve_revision(deal=self.deal, revision=self.v1, actor=self.bima)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.AGREED)

        v2 = create_revision(
            deal=self.deal,
            actor=self.rani,
            item_name="Nike Air Force 1 putih",
            price=Decimal("600000.00"),
        )
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.REVIEWING)
        self.assertFalse(v2.is_mutually_approved())

        with self.assertRaises(DealStateError):
            mark_shipped(deal=self.deal, actor=self.rani)

    def test_approval_requires_acknowledgement_and_retry_is_idempotent(self):
        self._join_bima()
        with self.assertRaises(DealStateError):
            approve_revision(
                deal=self.deal,
                revision=self.v1,
                actor=self.bima,
                acknowledged_limitations=False,
            )

        first = approve_revision(deal=self.deal, revision=self.v1, actor=self.bima)
        retry = approve_revision(deal=self.deal, revision=self.v1, actor=self.bima)
        self.assertEqual(first.pk, retry.pk)

        seller_first = approve_revision(deal=self.deal, revision=self.v1, actor=self.rani)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.AGREED)
        self.assertEqual(
            approve_revision(deal=self.deal, revision=self.v1, actor=self.rani).pk,
            seller_first.pk,
        )
        self.assertEqual(
            approve_revision(deal=self.deal, revision=self.v1, actor=self.bima).pk,
            first.pk,
        )

        buyer_draft, buyer_v1 = create_deal(
            actor=self.bima, creator_role=DealRole.BUYER, item_name="Lensa 50mm"
        )
        with self.assertRaises(DealStateError):
            approve_revision(deal=buyer_draft, revision=buyer_v1, actor=self.bima)

    def test_role_guards_and_cancellation_rules(self):
        invite = issue_invitation(deal=self.deal, actor=self.rani)
        self.deal = accept_invitation(token=invite.token, actor=self.bima)

        with self.assertRaises(DealPermissionError):
            create_revision(deal=self.deal, actor=self.bima, item_name="Diubah pembeli")
        with self.assertRaises(DealPermissionError):
            mark_shipped(deal=self.deal, actor=self.bima)

        q = ask_question(
            deal=self.deal,
            revision=self.v1,
            actor=self.bima,
            question_text="Ada box asli?",
        )
        with self.assertRaises(DealPermissionError):
            answer_question(question=q, actor=self.bima, answer_text="Jawab sendiri")

        cancel_deal(deal=self.deal, actor=self.bima)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.status, DealStatus.CANCELLED)

        with self.assertRaises(DealStateError):
            approve_revision(deal=self.deal, revision=self.v1, actor=self.rani)

    def test_cannot_cancel_or_revise_after_shipped(self):
        self._join_bima()
        approve_revision(deal=self.deal, revision=self.v1, actor=self.rani)
        approve_revision(deal=self.deal, revision=self.v1, actor=self.bima)
        mark_shipped(deal=self.deal, actor=self.rani)

        with self.assertRaises(DealStateError):
            cancel_deal(deal=self.deal, actor=self.bima)
        with self.assertRaises(DealStateError):
            create_revision(deal=self.deal, actor=self.rani, item_name="Edit telat")
        with self.assertRaises(DealPermissionError):
            mark_delivered(deal=self.deal, actor=self.rani)

    def test_cannot_answer_question_outside_reviewing_status(self):
        self._join_bima()
        q = ask_question(
            deal=self.deal,
            revision=self.v1,
            actor=self.bima,
            question_text="Ada minus di sol?",
        )
        v2 = create_revision(
            deal=self.deal,
            actor=self.rani,
            item_name="Nike Air Force 1 putih",
            known_defects="Sol sedikit menguning.",
        )
        approve_revision(deal=self.deal, revision=v2, actor=self.rani)
        approve_revision(deal=self.deal, revision=v2, actor=self.bima)

        for transition in (
            lambda: None,
            lambda: mark_shipped(deal=self.deal, actor=self.rani),
            lambda: mark_delivered(deal=self.deal, actor=self.bima),
            lambda: confirm_item_matches(deal=self.deal, actor=self.bima),
        ):
            transition()
            with self.assertRaises(DealStateError):
                answer_question(question=q, actor=self.rani, answer_text="Terlambat")

        deal2, d2_v1 = create_deal(
            actor=self.rani, creator_role=DealRole.SELLER, item_name="Kamera"
        )
        inv = issue_invitation(deal=deal2, actor=self.rani)
        deal2 = accept_invitation(token=inv.token, actor=self.bima)
        q2 = ask_question(
            deal=deal2, revision=d2_v1, actor=self.bima, question_text="Lensa aman?"
        )
        cancel_deal(deal=deal2, actor=self.rani)
        with self.assertRaises(DealStateError):
            answer_question(question=q2, actor=self.rani, answer_text="Aman")

    def test_answer_question_locks_deal_before_question(self):
        self._join_bima()
        q = ask_question(
            deal=self.deal,
            revision=self.v1,
            actor=self.bima,
            question_text="Outsole aman?",
        )

        locked_models = []
        original_sfu = QuerySet.select_for_update

        def track_sfu(qs, *args, **kwargs):
            locked_models.append(qs.model)
            return original_sfu(qs, *args, **kwargs)

        with patch.object(
            QuerySet, "select_for_update", autospec=True, side_effect=track_sfu
        ):
            answer_question(question=q, actor=self.rani, answer_text="Aman, masih tebal.")

        self.assertEqual(locked_models, [Deal, DealQuestion])