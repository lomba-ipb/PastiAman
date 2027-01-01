from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .models import Deal


class DealTests(TestCase):
    def setUp(self):
        self.seller = get_user_model().objects.create_user(username="seller")
        self.buyer = get_user_model().objects.create_user(username="buyer")
        self.deal = Deal.objects.create(seller=self.seller, buyer=self.buyer)

    def revision(self, number):
        return self.deal.revisions.create(
            number=number, created_by=self.seller, title="Sepatu",
            description="Putih", price="125000.00", terms="Termasuk ongkir",
        )

    def test_rejects_self_deal(self):
        with self.assertRaises(IntegrityError):
            Deal.objects.create(seller=self.seller, buyer=self.seller)

    def test_duplicate_revision_and_approval(self):
        first = self.revision(1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.revision(1)
        first.approvals.create(user=self.seller)
        with self.assertRaises(IntegrityError):
            first.approvals.create(user=self.seller)

    def test_only_latest_revision_can_be_approved_and_locked(self):
        first = self.revision(1)
        first.approvals.create(user=self.buyer)
        second = self.revision(2)
        self.assertTrue(first.approvals.filter(user=self.buyer).exists())
        self.assertFalse(second.approvals.exists())
        with self.assertRaises(ValidationError):
            first.approvals.create(user=self.seller)
        second.approvals.create(user=self.seller)
        self.deal.status = Deal.Status.LOCKED
        self.deal.locked_revision = second
        with self.assertRaises(ValidationError):
            self.deal.save()
        second.approvals.create(user=self.buyer)
        self.deal.save()
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.locked_revision, second)
        with self.assertRaises(ValidationError):
            self.revision(3)

    def test_rejects_outsider_approval_and_cross_deal_lock(self):
        revision = self.revision(1)
        with self.assertRaises(ValidationError):
            revision.approvals.create(user=get_user_model().objects.create_user(username="other"))
        revision.approvals.create(user=self.seller)
        revision.approvals.create(user=self.buyer)
        other = Deal.objects.create(seller=self.seller, buyer=self.buyer)
        other.status, other.locked_revision = Deal.Status.LOCKED, revision
        with self.assertRaises(ValidationError):
            other.save()

    def test_invitation_expires_and_cannot_be_reused(self):
        draft = Deal.objects.create(seller=self.seller)
        self.assertEqual(draft.category, "shoes")
        self.assertIsNone(draft.buyer)
        now = timezone.now()
        expired = draft.invitations.create(created_by=self.seller, expires_at=now)
        invite = draft.invitations.create(created_by=self.seller, expires_at=now + timedelta(hours=1))
        self.assertNotEqual(expired.token, invite.token)
        stale = draft.invitations.get(token=invite.token)
        invite.accepted_by, invite.accepted_at = self.buyer, now
        invite.save()
        for invalid in (expired, stale):
            invalid.accepted_by, invalid.accepted_at = self.buyer, timezone.now()
            with self.assertRaises(ValidationError):
                invalid.save()
