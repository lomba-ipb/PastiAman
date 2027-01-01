import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone


class Deal(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draf"
        LOCKED = "locked", "Disepakati"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, related_name="deals_as_seller")
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL, models.PROTECT, related_name="deals_as_buyer", null=True, blank=True
    )
    category = models.CharField(max_length=40, default="shoes")
    status = models.CharField(max_length=16, choices=Status, default=Status.DRAFT)
    locked_revision = models.ForeignKey(
        "ConditionRevision", models.PROTECT, related_name="+", null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=~Q(seller=F("buyer")), name="deals_distinct_parties"),
            models.CheckConstraint(
                condition=Q(status="draft", locked_revision=None)
                | Q(status="locked", locked_revision__isnull=False, buyer__isnull=False),
                name="deals_valid_lock",
            ),
        ]

    def latest_revision_id(self):
        return self.revisions.order_by("-number").values_list("pk", flat=True).first()

    @transaction.atomic
    def save(self, **kwargs):
        if not self._state.adding and Deal.objects.select_for_update().get(pk=self.pk).locked_revision_id:
            raise ValidationError("Kesepakatan sudah dikunci.")
        if self.locked_revision_id:
            if self.locked_revision_id != self.latest_revision_id():
                raise ValidationError("Hanya revisi terbaru transaksi ini yang dapat dikunci.")
            approvals = self.locked_revision.approvals.filter(user_id__in=[self.seller_id, self.buyer_id])
            if approvals.count() != 2:
                raise ValidationError("Persetujuan kedua pihak diperlukan.")
        super().save(**kwargs)


class ConditionRevision(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deal = models.ForeignKey(Deal, models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    description = models.TextField()
    declared_defects = models.TextField(blank=True)
    price = models.DecimalField(max_digits=15, decimal_places=2)
    terms = models.TextField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["deal", "number"], name="deals_unique_revision"),
            models.CheckConstraint(condition=Q(number__gte=1, price__gte=0), name="deals_valid_revision"),
        ]

    @transaction.atomic
    def save(self, **kwargs):
        deal = Deal.objects.select_for_update().get(pk=self.deal_id)
        if not self._state.adding or deal.locked_revision_id or self.created_by_id != deal.seller_id:
            raise ValidationError("Hanya penjual yang dapat menambah revisi sebelum dikunci.")
        super().save(**kwargs)


class Approval(models.Model):
    revision = models.ForeignKey(ConditionRevision, models.PROTECT, related_name="approvals")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT)
    approved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["revision", "user"], name="deals_unique_approval"),
        ]

    @transaction.atomic
    def save(self, **kwargs):
        deal = Deal.objects.select_for_update().get(pk=self.revision.deal_id)
        if not self._state.adding or self.user_id not in (deal.seller_id, deal.buyer_id):
            raise ValidationError("Persetujuan hanya dapat diberikan oleh pihak transaksi.")
        if deal.locked_revision_id or self.revision_id != deal.latest_revision_id():
            raise ValidationError("Revisi sudah dikunci atau digantikan.")
        super().save(**kwargs)


class DealInvitation(models.Model):
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    deal = models.ForeignKey(Deal, models.PROTECT, related_name="invitations")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, related_name="+")
    expires_at = models.DateTimeField()
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(accepted_at=None, accepted_by=None)
                | Q(accepted_at__lt=F("expires_at"), accepted_at__isnull=False, accepted_by__isnull=False),
                name="deals_valid_acceptance",
            ),
        ]

    @transaction.atomic
    def save(self, **kwargs):
        deal = Deal.objects.select_for_update().get(pk=self.deal_id)
        if deal.buyer_id or self.created_by_id != deal.seller_id or self.accepted_by_id == deal.seller_id:
            raise ValidationError("Undangan hanya berlaku untuk calon pembeli.")
        if not self._state.adding:
            invite = deal.invitations.get(pk=self.pk)
            if invite.accepted_at or invite.expires_at <= timezone.now():
                raise ValidationError("Undangan sudah digunakan atau kedaluwarsa.")
            kwargs["update_fields"] = ["accepted_by", "accepted_at"]
        super().save(**kwargs)
