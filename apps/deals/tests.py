import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.deals.models import (
    Approval,
    ConditionRevision,
    Deal,
    DealInvitation,
    DealQuestion,
    DealRole,
    DealStatus,
)

User = get_user_model()

class DealModelTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(username="rani", password="Password123!")
        self.bima = User.objects.create_user(username="bima", password="Password123!")
        self.outsider = User.objects.create_user(
            username="outsider", password="Password123!"
        )

    def test_deal_uses_uuid_and_supports_dual_roles_across_deals(self):
        sell_deal = Deal.objects.create(
            seller=self.rani, buyer=self.bima, created_by=self.rani
        )
        buy_deal = Deal.objects.create(
            seller=self.bima, buyer=self.rani, created_by=self.bima
        )

        self.assertIsInstance(sell_deal.id, uuid.UUID)
        self.assertEqual(sell_deal.status, DealStatus.DRAFT)
        self.assertEqual(sell_deal.role_for(self.rani), DealRole.SELLER)
        self.assertEqual(buy_deal.role_for(self.rani), DealRole.BUYER)
        self.assertTrue(sell_deal.is_participant(self.bima))
        self.assertFalse(sell_deal.is_participant(self.outsider))
        self.assertIsNone(sell_deal.role_for(None))

    def test_deal_rejects_same_user_as_seller_and_buyer(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Deal.objects.create(
                    seller=self.rani, buyer=self.rani, created_by=self.rani
                )

    def test_revision_enforces_unique_version_and_non_negative_price(self):
        deal = Deal.objects.create(seller=self.rani, created_by=self.rani)
        rev1 = ConditionRevision.objects.create(
            deal=deal,
            version=1,
            item_name="Nike Air Force 1 putih",
            item_size="42",
            price=Decimal("650000.00"),
            known_defects="Lecet ringan di ujung sepatu kiri.",
            shipping_terms="Ongkir ditanggung pembeli.",
            created_by=self.rani,
        )
        self.assertEqual(deal.latest_revision, rev1)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ConditionRevision.objects.create(
                    deal=deal, version=1, item_name="Duplikat", created_by=self.rani
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ConditionRevision.objects.create(
                    deal=deal,
                    version=2,
                    item_name="Harga negatif",
                    price=Decimal("-1.00"),
                    created_by=self.rani,
                )

    def test_approvals_are_bound_to_revision_not_deal(self):
        deal = Deal.objects.create(
            seller=self.rani, buyer=self.bima, created_by=self.rani
        )
        v1 = ConditionRevision.objects.create(
            deal=deal, version=1, item_name="Nike AF1", created_by=self.rani
        )
        seller_approval = Approval.objects.create(
            revision=v1, user=self.rani, role=DealRole.SELLER
        )
        self.assertFalse(seller_approval.acknowledged_limitations)
        self.assertFalse(v1.is_mutually_approved())

        Approval.objects.create(revision=v1, user=self.bima, role=DealRole.BUYER)
        self.assertTrue(v1.is_mutually_approved())

        v2 = ConditionRevision.objects.create(
            deal=deal, version=2, item_name="Nike AF1 + foto baru", created_by=self.rani
        )
        self.assertFalse(v2.is_mutually_approved())
        self.assertTrue(v1.is_mutually_approved())
        self.assertEqual(deal.latest_revision, v2)

    def test_approval_rejects_duplicate_role_for_same_revision(self):
        deal = Deal.objects.create(
            seller=self.rani, buyer=self.bima, created_by=self.rani
        )
        v1 = ConditionRevision.objects.create(
            deal=deal, version=1, item_name="Nike AF1", created_by=self.rani
        )
        Approval.objects.create(revision=v1, user=self.rani, role=DealRole.SELLER)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Approval.objects.create(
                    revision=v1, user=self.outsider, role=DealRole.SELLER
                )

class DealInvitationAndQuestionModelTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(username="rani2", password="Password123!")
        self.bima = User.objects.create_user(username="bima2", password="Password123!")
        self.deal = Deal.objects.create(seller=self.rani, created_by=self.rani)

    def test_invitation_generates_unique_token_and_tracks_usability(self):
        inv1 = DealInvitation.objects.create(
            deal=self.deal, target_role=DealRole.BUYER, created_by=self.rani
        )
        inv2 = DealInvitation.objects.create(
            deal=self.deal, target_role=DealRole.SELLER, created_by=self.bima
        )

        self.assertGreaterEqual(len(inv1.token), 32)
        self.assertNotEqual(inv1.token, inv2.token)
        self.assertTrue(inv1.is_usable())

        self.assertTrue(inv1.is_expired(now=inv1.expires_at))
        self.assertFalse(inv1.is_usable(now=inv1.expires_at + timedelta(seconds=1)))

        inv1.revoked_at = timezone.now()
        inv1.save(update_fields=["revoked_at"])
        self.assertTrue(inv1.is_revoked())
        self.assertFalse(inv1.is_usable())

        inv2.accepted_by = self.rani
        inv2.accepted_at = timezone.now()
        inv2.save(update_fields=["accepted_by", "accepted_at"])
        self.assertTrue(inv2.is_used())
        self.assertFalse(inv2.is_usable())

    def test_invitation_requires_paired_acceptance_fields(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DealInvitation.objects.create(
                    deal=self.deal,
                    target_role=DealRole.BUYER,
                    created_by=self.rani,
                    accepted_at=timezone.now(),
                )

    def test_question_tracks_open_answered_and_resulting_revision(self):
        v1 = ConditionRevision.objects.create(
            deal=self.deal, version=1, item_name="Nike AF1", created_by=self.rani
        )
        question = DealQuestion.objects.create(
            deal=self.deal,
            revision=v1,
            asked_by=self.bima,
            photo_label="Ujung sepatu kiri",
            question_text="Kak, lecet di ujung kiri itu sampai sobek nggak?",
        )
        self.assertFalse(question.is_answered)

        v2 = ConditionRevision.objects.create(
            deal=self.deal, version=2, item_name="Nike AF1", created_by=self.rani
        )
        question.answer_text = "Tidak sobek, hanya lecet di permukaan."
        question.answered_by = self.rani
        question.answered_at = timezone.now()
        question.resulting_revision = v2
        question.save()

        question.refresh_from_db()
        self.assertTrue(question.is_answered)
        self.assertEqual(question.resulting_revision, v2)

    def test_question_requires_paired_answer_fields(self):
        v1 = ConditionRevision.objects.create(
            deal=self.deal, version=1, item_name="Nike AF1", created_by=self.rani
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DealQuestion.objects.create(
                    deal=self.deal,
                    revision=v1,
                    asked_by=self.bima,
                    question_text="Masih mulus?",
                    answered_by=self.rani,
                )