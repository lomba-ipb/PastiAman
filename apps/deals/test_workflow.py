from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.deals.models import DealRole, DealStatus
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