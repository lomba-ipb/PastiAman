"""Authorized read selectors for evidence photos, UI capture slots, and inspection bridges."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.evidence.angles import AngleSpec, DEFAULT_CATEGORY, angle_specs_for
from apps.evidence.models import EvidenceKind, EvidencePhoto, EvidenceStage, RevisionEvidence
from apps.evidence.permissions import EvidenceNotFoundError, require_deal_participant
from apps.evidence.validation import MAX_FILE_BYTES
from integrations.storage import DEFAULT_READ_TTL_SECONDS, PresignedUrl, get_evidence_storage


@dataclass(frozen=True)
class AngleSlot:
    spec: AngleSpec
    photo: EvidencePhoto | None


@dataclass(frozen=True)
class ComparisonSlot:
    spec: AngleSpec
    presell_photo: EvidencePhoto | None
    postsell_photo: EvidencePhoto | None


@dataclass(frozen=True)
class StageEvidenceSnapshot:
    stage: str
    revision_id: int | None
    guided_slots: tuple[AngleSlot, ...]
    closeups: tuple[EvidencePhoto, ...]

    @property
    def required_count(self) -> int:
        return len(self.guided_slots)

    @property
    def covered_count(self) -> int:
        return sum(1 for slot in self.guided_slots if slot.photo is not None)

    @property
    def missing_angles(self) -> tuple[str, ...]:
        return tuple(slot.spec.code for slot in self.guided_slots if slot.photo is None)

    @property
    def is_complete(self) -> bool:
        return self.covered_count == self.required_count


@dataclass(frozen=True)
class EvidenceDescriptor:
    """Immutable metadata view shaped for apps/inspections contracts."""

    evidence_id: str
    stage: str
    kind: str
    angle: str | None
    content_type: str
    sha256: str
    width: int
    height: int

    def to_inspection_dict(self) -> dict:
        return {"evidence_id": self.evidence_id, "kind": self.kind, "angle": self.angle}

    def to_comparison_dict(self) -> dict:
        return {"evidence_id": self.evidence_id, "stage": self.stage, "kind": self.kind, "angle": self.angle}


def _to_descriptor(photo: EvidencePhoto) -> EvidenceDescriptor:
    return EvidenceDescriptor(
        evidence_id=str(photo.id),
        stage=photo.stage,
        kind=photo.kind,
        angle=photo.angle,
        content_type=photo.content_type,
        sha256=photo.sha256,
        width=photo.width,
        height=photo.height,
    )


def _parse_photo_uuid(raw_id) -> UUID:
    try:
        return raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise EvidenceNotFoundError("Foto bukti tidak ditemukan untuk transaksi ini.") from exc


def get_authorized_photo(*, deal, photo_id, actor) -> EvidencePhoto:
    """Return one EvidencePhoto only if actor participates in deal and photo belongs to deal."""
    require_deal_participant(deal, actor)
    parsed_id = _parse_photo_uuid(photo_id)
    photo = EvidencePhoto.objects.filter(pk=parsed_id, deal=deal).first()
    if photo is None:
        raise EvidenceNotFoundError("Foto bukti tidak ditemukan untuk transaksi ini.")
    return photo


def get_authorized_photo_url(
    *, deal, photo_id, actor, expires_in: int = DEFAULT_READ_TTL_SECONDS,
    storage=None, now: datetime | None = None,
) -> PresignedUrl:
    """Authorize participant access before issuing a short-lived private read URL."""
    photo = get_authorized_photo(deal=deal, photo_id=photo_id, actor=actor)
    backend = storage or get_evidence_storage()
    return backend.create_read_url(photo.object_key, expires_in=expires_in, now=now)


def read_authorized_photo_bytes(
    *, deal, photo_id, actor, storage=None, max_bytes: int = MAX_FILE_BYTES,
) -> bytes:
    """Authorize participant access before reading original photo bytes from private storage."""
    photo = get_authorized_photo(deal=deal, photo_id=photo_id, actor=actor)
    backend = storage or get_evidence_storage()
    return backend.read_bytes(photo.object_key, max_bytes=max_bytes)


def _build_snapshot(stage: str, revision_id: int | None, photos, category: str) -> StageEvidenceSnapshot:
    specs = angle_specs_for(category)
    guided_by_angle = {p.angle: p for p in photos if p.kind == EvidenceKind.GUIDED and p.angle}
    guided_slots = tuple(AngleSlot(spec=spec, photo=guided_by_angle.get(spec.code)) for spec in specs)
    closeups = tuple(p for p in photos if p.kind == EvidenceKind.CLOSEUP)
    return StageEvidenceSnapshot(stage=stage, revision_id=revision_id, guided_slots=guided_slots, closeups=closeups)


def get_presell_evidence_slots(
    *, deal, revision, actor, category: str = DEFAULT_CATEGORY,
) -> StageEvidenceSnapshot:
    """Return guided angle slots and defect close-ups for one authorized presell revision."""
    require_deal_participant(deal, actor)
    if revision is None or revision.deal_id != deal.pk:
        raise EvidenceNotFoundError("Versi kondisi tidak ditemukan untuk transaksi ini.")
    links = (
        RevisionEvidence.objects.select_related("photo")
        .filter(revision=revision, photo__deal=deal, photo__stage=EvidenceStage.PRESELL)
        .order_by("created_at")
    )
    return _build_snapshot(EvidenceStage.PRESELL, revision.pk, [link.photo for link in links], category)


def get_postsell_evidence_slots(
    *, deal, actor, category: str = DEFAULT_CATEGORY,
) -> StageEvidenceSnapshot:
    """Return active delivery photos bound to deal.locked_revision (excluding superseded retakes)."""
    require_deal_participant(deal, actor)
    locked_rev = deal.locked_revision
    if locked_rev is None:
        return _build_snapshot(EvidenceStage.POSTSELL, None, (), category)
    photos = list(
        EvidencePhoto.objects.filter(
            deal=deal, revision=locked_rev, stage=EvidenceStage.POSTSELL, is_active=True,
        ).order_by("created_at")
    )
    return _build_snapshot(EvidenceStage.POSTSELL, locked_rev.pk, photos, category)


def get_delivery_comparison_slots(
    *, deal, actor, category: str = DEFAULT_CATEGORY,
) -> tuple[ComparisonSlot, ...]:
    """Pair locked presell reference angles with active postsell delivery photos."""
    require_deal_participant(deal, actor)
    if deal.locked_revision is None:
        return tuple(ComparisonSlot(spec=spec, presell_photo=None, postsell_photo=None) for spec in angle_specs_for(category))
    presell = get_presell_evidence_slots(deal=deal, revision=deal.locked_revision, actor=actor, category=category)
    postsell = get_postsell_evidence_slots(deal=deal, actor=actor, category=category)
    return tuple(
        ComparisonSlot(spec=pre.spec, presell_photo=pre.photo, postsell_photo=post.photo)
        for pre, post in zip(presell.guided_slots, postsell.guided_slots, strict=True)
    )


def _descriptors_from_snapshot(snapshot: StageEvidenceSnapshot) -> tuple[EvidenceDescriptor, ...]:
    guided = [_to_descriptor(slot.photo) for slot in snapshot.guided_slots if slot.photo is not None]
    closeups = [_to_descriptor(photo) for photo in snapshot.closeups]
    return tuple(guided + closeups)


def list_presell_evidence_descriptors(
    *, deal, revision, actor, category: str = DEFAULT_CATEGORY,
) -> tuple[EvidenceDescriptor, ...]:
    """Return authorized presell evidence metadata in deterministic angle + closeup order."""
    return _descriptors_from_snapshot(
        get_presell_evidence_slots(deal=deal, revision=revision, actor=actor, category=category)
    )


def list_postsell_evidence_descriptors(
    *, deal, actor, category: str = DEFAULT_CATEGORY,
) -> tuple[EvidenceDescriptor, ...]:
    """Return authorized active postsell evidence metadata for deal.locked_revision."""
    return _descriptors_from_snapshot(
        get_postsell_evidence_slots(deal=deal, actor=actor, category=category)
    )
