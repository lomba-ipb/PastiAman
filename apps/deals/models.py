import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q


class DealRole(models.TextChoices):
    SELLER = "seller", "Penjual"
    BUYER = "buyer", "Pembeli"


class DealStatus(models.TextChoices):
    DRAFT = "draft", "Draf pribadi"
    REVIEWING = "reviewing", "Peninjauan kondisi"
    AGREED = "agreed", "Disepakati"
    SHIPPED = "shipped", "Dalam pengiriman"
    DELIVERED = "delivered", "Paket diterima"
    COMPLETED = "completed", "Selesai"
    DISPUTED = "disputed", "Dalam laporan"
    CANCELLED = "cancelled", "Dibatalkan"


class Deal(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="deals_as_seller",
        null=True,
        blank=True,
    )
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="deals_as_buyer",
        null=True,
        blank=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_deals",
    )
    status = models.CharField(
        max_length=20,
        choices=DealStatus.choices,
        default=DealStatus.DRAFT,
    )
    locked_revision = models.ForeignKey(
        "ConditionRevision",
        on_delete=models.PROTECT,
        related_name="locked_deals",
        null=True,
        blank=True,
    )
    shipped_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(seller__isnull=True)
                | Q(buyer__isnull=True)
                | ~Q(seller=F("buyer")),
                name="deals_distinct_seller_and_buyer",
            ),
        ]

    def __str__(self):
        return f"Deal {self.id} ({self.status})"

    def role_for(self, user):
        if not user or not getattr(user, "is_authenticated", False):
            return None
        if self.seller_id == user.id:
            return DealRole.SELLER
        if self.buyer_id == user.id:
            return DealRole.BUYER
        return None

    def is_participant(self, user):
        return self.role_for(user) is not None

    @property
    def latest_revision(self):
        return self.revisions.order_by("-version").first()


class ConditionRevision(models.Model):
    deal = models.ForeignKey(
        Deal,
        on_delete=models.CASCADE,
        related_name="revisions",
    )
    version = models.PositiveIntegerField()
    item_name = models.CharField(max_length=200)
    item_size = models.CharField(max_length=60, blank=True)
    price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    description = models.TextField(blank=True)
    known_defects = models.TextField(blank=True)
    shipping_terms = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_condition_revisions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["version"]
        constraints = [
            models.UniqueConstraint(
                fields=["deal", "version"],
                name="deals_unique_revision_version",
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1),
                name="deals_revision_version_gte_1",
            ),
            models.CheckConstraint(
                condition=Q(price__isnull=True) | Q(price__gte=0),
                name="deals_revision_price_non_negative",
            ),
        ]

    def __str__(self):
        return f"{self.item_name} (v{self.version})"

    def approved_roles(self):
        return set(self.approvals.values_list("role", flat=True))

    def is_mutually_approved(self):
        return self.approved_roles() == {DealRole.SELLER, DealRole.BUYER}


class Approval(models.Model):
    revision = models.ForeignKey(
        ConditionRevision,
        on_delete=models.CASCADE,
        related_name="approvals",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="deal_approvals",
    )
    role = models.CharField(max_length=10, choices=DealRole.choices)
    acknowledged_limitations = models.BooleanField(default=True)
    approved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["approved_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "role"],
                name="deals_unique_approval_per_revision_role",
            ),
            models.UniqueConstraint(
                fields=["revision", "user"],
                name="deals_unique_approval_per_revision_user",
            ),
        ]

    def __str__(self):
        return f"{self.role} approved v{self.revision.version}"