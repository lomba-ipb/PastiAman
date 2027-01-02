from django.contrib import admin

from apps.evidence.models import EvidencePhoto, EvidenceUpload, RevisionEvidence


@admin.register(EvidenceUpload)
class EvidenceUploadAdmin(admin.ModelAdmin):
    list_display = ("id", "deal", "stage", "kind", "angle", "uploader", "expires_at", "finalized_at", "failed_at")
    list_filter = ("stage", "kind")


@admin.register(EvidencePhoto)
class EvidencePhotoAdmin(admin.ModelAdmin):
    list_display = ("id", "deal", "revision", "stage", "kind", "angle", "content_type", "size_bytes", "is_active", "created_at")
    list_filter = ("stage", "kind", "is_active")


@admin.register(RevisionEvidence)
class RevisionEvidenceAdmin(admin.ModelAdmin):
    list_display = ("revision", "photo", "angle", "created_at")
    list_filter = ("angle",)
