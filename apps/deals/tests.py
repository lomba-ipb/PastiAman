import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.deals.models import Approval, ConditionRevision, Deal, DealRole, DealStatus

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
        Approval.objects.create(revision=v1, user=self.rani, role=DealRole.SELLER)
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