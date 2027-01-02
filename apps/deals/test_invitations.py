from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.query import QuerySet
from django.test import TestCase
from django.utils import timezone

from apps.deals.models import Deal, DealInvitation, DealRole, DealStatus
from apps.deals.permissions import (
    DealPermissionError,
    DealStateError,
    InvitationError,
)
from apps.deals.services import accept_invitation, create_deal, issue_invitation

User = get_user_model()


class DealDraftAndInvitationServiceTests(TestCase):
    def setUp(self):
        self.rani = User.objects.create_user(username="rani_inv", password="Password123!")
        self.bima = User.objects.create_user(username="bima_inv", password="Password123!")
        self.outsider = User.objects.create_user(
            username="outsider_inv", password="Password123!"
        )

    def test_seller_creates_draft_with_version_one(self):
        deal, rev = create_deal(
            actor=self.rani,
            creator_role=DealRole.SELLER,
            item_name="Nike Air Force 1 putih",
            item_size="42",
            price=Decimal("650000.00"),
            known_defects="Lecet ringan di ujung kiri.",
            shipping_terms="Ongkir ditanggung pembeli.",
        )
        self.assertEqual(deal.seller, self.rani)
        self.assertIsNone(deal.buyer)
        self.assertEqual(deal.status, DealStatus.DRAFT)
        self.assertEqual(rev.version, 1)
        self.assertEqual(rev.price, Decimal("650000.00"))

    def test_buyer_creates_request_draft_without_price(self):
        deal, rev = create_deal(
            actor=self.bima,
            creator_role=DealRole.BUYER,
            item_name="Nike Air Force 1 putih, ukuran 42",
            description="Kak, boleh minta foto ujung sepatu kiri?",
        )
        self.assertEqual(deal.buyer, self.bima)
        self.assertIsNone(deal.seller)
        self.assertIsNone(rev.price)

    def test_issue_invitation_revokes_previous_and_blocks_unauthorized(self):
        deal, _ = create_deal(
            actor=self.rani, creator_role=DealRole.SELLER, item_name="Nike AF1"
        )
        with self.assertRaises(DealPermissionError):
            issue_invitation(deal=deal, actor=self.outsider)

        first = issue_invitation(deal=deal, actor=self.rani)
        second = issue_invitation(deal=deal, actor=self.rani)
        first.refresh_from_db()

        self.assertEqual(second.target_role, DealRole.BUYER)
        self.assertTrue(first.is_revoked())
        self.assertTrue(second.is_usable())

    def test_accept_invitation_once_and_reject_second_recipient(self):
        deal, _ = create_deal(
            actor=self.rani, creator_role=DealRole.SELLER, item_name="Nike AF1"
        )
        invite = issue_invitation(deal=deal, actor=self.rani)

        joined = accept_invitation(token=invite.token, actor=self.bima)
        invite.refresh_from_db()

        self.assertEqual(joined.buyer, self.bima)
        self.assertEqual(joined.status, DealStatus.REVIEWING)
        self.assertEqual(invite.accepted_by, self.bima)

        with self.assertRaises(InvitationError):
            accept_invitation(token=invite.token, actor=self.outsider)

        with self.assertRaises(DealStateError):
            issue_invitation(deal=joined, actor=self.rani)

    def test_seller_accepts_buyer_initiated_request(self):
        deal, _ = create_deal(
            actor=self.bima, creator_role=DealRole.BUYER, item_name="Nike AF1"
        )
        invite = issue_invitation(deal=deal, actor=self.bima)
        self.assertEqual(invite.target_role, DealRole.SELLER)

        joined = accept_invitation(token=invite.token, actor=self.rani)
        self.assertEqual(joined.seller, self.rani)
        self.assertEqual(joined.buyer, self.bima)
        self.assertEqual(joined.status, DealStatus.REVIEWING)

    def test_rejects_self_accept_expired_revoked_and_unknown_tokens(self):
        deal, _ = create_deal(
            actor=self.rani, creator_role=DealRole.SELLER, item_name="Nike AF1"
        )
        invite = issue_invitation(deal=deal, actor=self.rani)

        with self.assertRaises(InvitationError):
            accept_invitation(token=invite.token, actor=self.rani)

        DealInvitation.objects.filter(pk=invite.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        with self.assertRaises(InvitationError):
            accept_invitation(token=invite.token, actor=self.bima)

        fresh = issue_invitation(deal=deal, actor=self.rani)
        DealInvitation.objects.filter(pk=fresh.pk).update(revoked_at=timezone.now())
        with self.assertRaises(InvitationError):
            accept_invitation(token=fresh.token, actor=self.bima)

        with self.assertRaises(InvitationError):
            accept_invitation(token="token-palsu-tidak-ada", actor=self.bima)

    def test_accept_invitation_locks_deal_before_invitation(self):
        deal, _ = create_deal(
            actor=self.rani, creator_role=DealRole.SELLER, item_name="Nike AF1"
        )
        invite = issue_invitation(deal=deal, actor=self.rani)

        locked_models = []
        original_sfu = QuerySet.select_for_update

        def track_sfu(qs, *args, **kwargs):
            locked_models.append(qs.model)
            return original_sfu(qs, *args, **kwargs)

        with patch.object(
            QuerySet, "select_for_update", autospec=True, side_effect=track_sfu
        ):
            accept_invitation(token=invite.token, actor=self.bima)

        self.assertEqual(locked_models, [Deal, DealInvitation])