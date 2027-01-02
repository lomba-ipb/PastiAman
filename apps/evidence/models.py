from datetime import timedelta
import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from apps.evidence.angles import angle_choices_for
from integrations.storage import DEFAULT_UPLOAD_TTL_SECONDS

ANGLE_CHOICES = angle_choices_for()


def default_upload_expiry():
    return timezone.now() + timedelta(seconds=DEFAULT_UPLOAD_TTL_SECONDS)


class EvidenceStage(models.TextChoices):
    PRESELL = "PRESELL", "Prapenjualan"
    POSTSELL = "POSTSELL", "Pascapengiriman"


class EvidenceKind(models.TextChoices):
    GUIDED = "GUIDED", "Foto panduan"
    CLOSEUP = "CLOSEUP", "Detail kerusakan"


class EvidenceContentType(models.TextChoices):
    JPEG = "image/jpeg", "JPEG"
    PNG = "image/png", "PNG"


_KIND_ANGLE_Q = (
    (Q(kind=EvidenceKind.GUIDED, angle__isnull=False) & ~Q(angle=""))
    | Q(kind=EvidenceKind.CLOSEUP, angle__isnull=True)
)


class EvidenceUpload(models.Model):
    """Short-lived, single-use upload ticket issued before direct storage PUT."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    deal = models.ForeignKey("deals.Deal", on_delete=models.CASCADE, related_name="evidence_uploads")
    target_revision = models.ForeignKey("deals.ConditionRevision", on_delete=models.CASCADE, related_name="evidence_uploads")
    uploader = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="evidence_uploads")
    stage = models.CharField(max_length=10, choices=EvidenceStage.choices)
    kind = models.CharField(max_length=10, choices=EvidenceKind.choices)
    angle = models.CharField(max_length=20, choices=ANGLE_CHOICES, null=True, blank=True)
    object_key = models.CharField(max_length=255, unique=True)
    expires_at = models.DateTimeField(default=default_upload_expiry)
    finalized_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=_KIND_ANGLE_Q, name="evidence_upload_kind_angle_consistent"),
            models.CheckConstraint(
                condition=~(Q(finalized_at__isnull=False) & Q(failed_at__isnull=False)),
                name="evidence_upload_not_finalized_and_failed",
            ),
        ]

    def __str__(self):
        return f"Upload {self.id} ({self.stage} {self.angle or self.kind})"

    def is_expired(self, now=None):
        return (now or timezone.now()) >= self.expires_at

    def is_finalized(self):
        return self.finalized_at is not None

    def is_failed(self):
        return self.failed_at is not None

    def is_pending(self, now=None):
        return not self.is_finalized() and not self.is_failed() and not self.is_expired(now=now)


class EvidencePhoto(models.Model):
    """Immutable verified original evidence photo stored in private storage."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    upload = models.OneToOneField(EvidenceUpload, on_delete=models.PROTECT, related_name="photo")
    deal = models.ForeignKey("deals.Deal", on_delete=models.PROTECT, related_name="evidence_photos")
    revision = models.ForeignKey("deals.ConditionRevision", on_delete=models.PROTECT, related_name="created_evidence_photos")
    uploader = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="uploaded_evidence_photos")
    stage = models.CharField(max_length=10, choices=EvidenceStage.choices)
    kind = models.CharField(max_length=10, choices=EvidenceKind.choices)
    angle = models.CharField(max_length=20, choices=ANGLE_CHOICES, null=True, blank=True)
    object_key = models.CharField(max_length=255, unique=True)
    sha256 = models.CharField(max_length=64)
    content_type = models.CharField(max_length=32, choices=EvidenceContentType.choices)
    size_bytes = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    is_active = models.BooleanField(default=True)
    superseded_by = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="supersedes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(condition=_KIND_ANGLE_Q, name="evidence_photo_kind_angle_consistent"),
            models.CheckConstraint(
                condition=Q(size_bytes__gt=0, width__gt=0, height__gt=0),
                name="evidence_photo_positive_dimensions_and_size",
            ),
            models.CheckConstraint(
                condition=Q(superseded_by__isnull=True) | (Q(is_active=False) & ~Q(superseded_by=F("id"))),
                name="evidence_photo_superseded_inactive_and_distinct",
            ),
            models.UniqueConstraint(
                fields=["deal", "revision", "angle"],
                condition=Q(stage=EvidenceStage.POSTSELL, kind=EvidenceKind.GUIDED, is_active=True),
                name="evidence_unique_active_postsell_guided_angle",
            ),
        ]

    def __str__(self):
        return f"Photo {self.id} ({self.stage} {self.angle or self.kind})"


class RevisionEvidence(models.Model):
    """Immutable snapshot mapping a ConditionRevision to its PRESELL EvidencePhotos."""

    revision = models.ForeignKey("deals.ConditionRevision", on_delete=models.CASCADE, related_name="evidence_links")
    photo = models.ForeignKey(EvidencePhoto, on_delete=models.PROTECT, related_name="revision_links")
    angle = models.CharField(max_length=20, choices=ANGLE_CHOICES, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["revision", "photo"], name="evidence_unique_photo_per_revision"),
            models.UniqueConstraint(
                fields=["revision", "angle"],
                condition=Q(angle__isnull=False),
                name="evidence_unique_guided_angle_per_revision",
            ),
            models.CheckConstraint(
                condition=Q(angle__isnull=True) | ~Q(angle=""),
                name="evidence_revision_angle_not_empty",
            ),
        ]

    def __str__(self):
        return f"v{self.revision.version} -> {self.photo_id} ({self.angle or 'closeup'})"
