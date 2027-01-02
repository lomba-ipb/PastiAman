from dataclasses import dataclass
from uuid import UUID, uuid4

from django.db import transaction
from django.utils import timezone

from apps.deals.models import ConditionRevision, Deal, DealStatus
from apps.evidence.models import (
    EvidenceContentType, EvidenceKind, EvidencePhoto, EvidenceStage, EvidenceUpload, RevisionEvidence,
)
from apps.evidence.permissions import (
    EvidenceNotFoundError, EvidencePermissionError, EvidenceStateError,
    require_authenticated, require_deal_participant, require_presell_manage_permission, require_upload_permission,
)
from apps.evidence.validation import (
    MAX_FILE_BYTES, EvidenceValidationError, validate_photo_bytes, validate_photo_slot,
)
from integrations.storage import (
    DEFAULT_UPLOAD_TTL_SECONDS, EvidenceObjectNotFound, EvidenceObjectTooLarge, EvidenceStorageError,
    PresignedUrl, build_evidence_object_key, get_evidence_storage,
)


@dataclass(frozen=True)
class UploadTicket:
    upload: EvidenceUpload
    presigned: PresignedUrl


def _parse_uuid(raw_id, not_found_message: str) -> UUID:
    try:
        return raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise EvidenceNotFoundError(not_found_message) from exc


def _ensure_editable_presell_revision(locked_deal, actor) -> ConditionRevision:
    """Return latest revision, or mint v+1 (carrying forward photos) if approved or questioned."""
    current = locked_deal.latest_revision
    if current is None:
        raise EvidenceStateError("Versi kondisi barang belum tersedia.")
    if locked_deal.status != DealStatus.AGREED and not current.approvals.exists() and not current.questions.exists():
        return current

    new_rev = ConditionRevision.objects.create(
        deal=locked_deal, version=current.version + 1, item_name=current.item_name,
        item_size=current.item_size, price=current.price, description=current.description,
        known_defects=current.known_defects, shipping_terms=current.shipping_terms, created_by=actor,
    )
    links = [
        RevisionEvidence(revision=new_rev, photo_id=link.photo_id, angle=link.angle)
        for link in RevisionEvidence.objects.filter(revision=current)
    ]
    if links:
        RevisionEvidence.objects.bulk_create(links)
    if locked_deal.status == DealStatus.AGREED:
        locked_deal.status = DealStatus.REVIEWING
        locked_deal.save(update_fields=["status", "updated_at"])
    return new_rev


def request_upload(
    *, deal, actor, stage: str, kind: str, angle: str | None = None,
    content_type: str | None = None, storage=None, now=None,
) -> UploadTicket:
    require_authenticated(actor)
    clean_kind, clean_angle = validate_photo_slot(kind, angle)
    cleaned_ct = (content_type or "").strip() or None
    if cleaned_ct is not None and cleaned_ct not in EvidenceContentType.values:
        raise EvidenceValidationError("Format foto tidak didukung. Gunakan foto JPEG atau PNG.", code="unsupported_format")

    backend = storage or get_evidence_storage()
    current_time = now or timezone.now()
    with transaction.atomic():
        locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
        _, target_revision = require_upload_permission(locked_deal, actor, stage)
        upload_id = uuid4()
        object_key = build_evidence_object_key(deal_id=locked_deal.id, stage=stage, upload_id=upload_id)
        presigned = backend.create_upload_url(
            object_key, content_type=cleaned_ct, expires_in=DEFAULT_UPLOAD_TTL_SECONDS, now=current_time,
        )
        upload = EvidenceUpload.objects.create(
            id=upload_id, deal=locked_deal, target_revision=target_revision, uploader=actor,
            stage=stage, kind=clean_kind, angle=clean_angle, object_key=object_key, expires_at=presigned.expires_at,
        )
    return UploadTicket(upload=upload, presigned=presigned)


def finalize_upload(*, deal, upload_id, actor, storage=None, now=None) -> EvidencePhoto:
    require_authenticated(actor)
    parsed_id = _parse_uuid(upload_id, "Tiket unggahan tidak ditemukan untuk transaksi ini.")
    backend = storage or get_evidence_storage()
    current_time = now or timezone.now()
    deferred_error = cleanup_key = photo = None

    with transaction.atomic():
        locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
        require_deal_participant(locked_deal, actor)
        upload = EvidenceUpload.objects.select_for_update().filter(pk=parsed_id, deal=locked_deal).first()
        if upload is None:
            raise EvidenceNotFoundError("Tiket unggahan tidak ditemukan untuk transaksi ini.")
        if upload.uploader_id != actor.id:
            raise EvidencePermissionError("Tiket unggahan ini bukan milik akunmu.")
        if upload.is_finalized():
            return upload.photo
        if upload.is_failed():
            raise EvidenceStateError("Tiket unggahan ini sudah gagal digunakan. Mulai unggahan baru.")

        _, target_revision = require_upload_permission(locked_deal, actor, upload.stage)
        if upload.stage == EvidenceStage.POSTSELL and upload.target_revision_id != target_revision.pk:
            raise EvidenceStateError("Tiket unggahan tidak cocok dengan versi kondisi terkunci.")
        if upload.is_expired(now=current_time):
            raise EvidenceStateError("Tiket unggahan sudah kedaluwarsa. Mulai unggahan baru.")

        try:
            verified = validate_photo_bytes(backend.read_bytes(upload.object_key, max_bytes=MAX_FILE_BYTES))
        except EvidenceObjectNotFound as exc:
            raise EvidenceStateError("File foto belum ditemukan di penyimpanan. Unggah foto terlebih dahulu.") from exc
        except (EvidenceObjectTooLarge, EvidenceValidationError) as exc:
            upload.failed_at = current_time
            upload.save(update_fields=["failed_at"])
            cleanup_key = upload.object_key
            deferred_error = (
                exc if isinstance(exc, EvidenceValidationError)
                else EvidenceValidationError("Ukuran foto melebihi batas maksimal 10 MB.", code="file_too_large")
            )
        except EvidenceStorageError as exc:
            raise EvidenceStateError("Gagal memverifikasi foto di penyimpanan sementara. Coba lagi.") from exc

        if deferred_error is None:
            base_fields = dict(
                upload=upload, deal=locked_deal, uploader=actor, stage=upload.stage, kind=upload.kind,
                angle=upload.angle, object_key=upload.object_key, sha256=verified.sha256,
                content_type=verified.content_type, size_bytes=verified.size_bytes,
                width=verified.width, height=verified.height,
            )
            if upload.stage == EvidenceStage.PRESELL:
                photo_rev = _ensure_editable_presell_revision(locked_deal, actor)
                photo = EvidencePhoto.objects.create(revision=photo_rev, **base_fields)
                if upload.kind == EvidenceKind.GUIDED:
                    RevisionEvidence.objects.filter(revision=photo_rev, angle=upload.angle).delete()
                RevisionEvidence.objects.create(revision=photo_rev, photo=photo, angle=upload.angle)
            else:
                existing = (
                    EvidencePhoto.objects.select_for_update().filter(
                        deal=locked_deal, revision=target_revision, stage=EvidenceStage.POSTSELL,
                        kind=EvidenceKind.GUIDED, angle=upload.angle, is_active=True,
                    ).first()
                    if upload.kind == EvidenceKind.GUIDED else None
                )
                photo = EvidencePhoto.objects.create(revision=target_revision, is_active=(existing is None), **base_fields)
                if existing is not None:
                    existing.is_active, existing.superseded_by = False, photo
                    existing.save(update_fields=["is_active", "superseded_by"])
                    photo.is_active = True
                    photo.save(update_fields=["is_active"])
            upload.finalized_at = current_time
            upload.save(update_fields=["finalized_at"])

    if deferred_error is not None:
        try:
            backend.delete_object(cleanup_key)
        except EvidenceStorageError:
            pass
        raise deferred_error
    return photo


def remove_presell_photo(*, deal, photo_id, actor) -> ConditionRevision:
    require_authenticated(actor)
    parsed_id = _parse_uuid(photo_id, "Foto tidak ditemukan pada versi kondisi aktif.")
    with transaction.atomic():
        locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
        current = require_presell_manage_permission(locked_deal, actor)
        exists = RevisionEvidence.objects.filter(
            revision=current, photo_id=parsed_id, photo__deal=locked_deal, photo__stage=EvidenceStage.PRESELL,
        ).exists()
        if not exists:
            raise EvidenceNotFoundError("Foto tidak ditemukan pada versi kondisi aktif.")
        target_rev = _ensure_editable_presell_revision(locked_deal, actor)
        RevisionEvidence.objects.filter(revision=target_rev, photo_id=parsed_id).delete()
        return target_rev
