from apps.deals.models import DealRole, DealStatus
from apps.evidence.models import EvidenceStage

PRESELL_UPLOAD_STATUSES = frozenset({DealStatus.DRAFT, DealStatus.REVIEWING, DealStatus.AGREED})
POSTSELL_UPLOAD_STATUSES = frozenset({DealStatus.DELIVERED})


class EvidenceError(Exception):
    """Base domain error for evidence operations."""


class EvidencePermissionError(EvidenceError):
    """Raised when an actor may not access or modify evidence on a deal."""


class EvidenceStateError(EvidenceError):
    """Raised when the deal or upload ticket state disallows the requested action."""


class EvidenceNotFoundError(EvidenceError):
    """Raised when an upload ticket or evidence photo does not exist on the deal."""


def require_authenticated(user):
    if not user or not getattr(user, "is_authenticated", False):
        raise EvidencePermissionError("Silakan masuk ke akunmu terlebih dahulu.")


def require_deal_participant(deal, user) -> str:
    require_authenticated(user)
    role = deal.role_for(user)
    if role is None:
        raise EvidencePermissionError("Kamu tidak memiliki akses ke transaksi ini.")
    return role


def require_upload_permission(deal, user, stage: str):
    role = require_deal_participant(deal, user)
    if stage == EvidenceStage.PRESELL:
        if role != DealRole.SELLER:
            raise EvidencePermissionError("Hanya penjual yang dapat mengunggah foto kondisi awal.")
        if deal.status not in PRESELL_UPLOAD_STATUSES:
            raise EvidenceStateError("Foto kondisi awal tidak dapat diubah pada status transaksi ini.")
        if deal.latest_revision is None:
            raise EvidenceStateError("Versi kondisi barang belum tersedia.")
        return role, deal.latest_revision
    if stage == EvidenceStage.POSTSELL:
        if role != DealRole.BUYER:
            raise EvidencePermissionError("Hanya pembeli yang dapat mengunggah foto saat barang diterima.")
        if deal.status not in POSTSELL_UPLOAD_STATUSES:
            raise EvidenceStateError("Foto penerimaan hanya dapat diunggah setelah paket ditandai diterima.")
        if deal.locked_revision is None:
            raise EvidenceStateError("Versi kondisi terkunci tidak ditemukan untuk transaksi ini.")
        return role, deal.locked_revision
    raise EvidenceStateError("Tahap bukti foto tidak valid.")


def require_presell_manage_permission(deal, user):
    _, revision = require_upload_permission(deal, user, EvidenceStage.PRESELL)
    return revision
