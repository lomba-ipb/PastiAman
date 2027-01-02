from apps.deals.models import DealRole, DealStatus


class DealError(Exception):
    """Base domain error for deal operations."""


class DealPermissionError(DealError):
    """Raised when an actor is not allowed to perform a deal action."""


class DealStateError(DealError):
    """Raised when a deal is not in a valid state for the requested action."""


class InvitationError(DealError):
    """Raised when an invitation cannot be issued or accepted."""


def require_authenticated(user):
    if not user or not getattr(user, "is_authenticated", False):
        raise DealPermissionError("Silakan masuk ke akunmu terlebih dahulu.")


def require_participant(deal, user):
    require_authenticated(user)
    role = deal.role_for(user)
    if role is None:
        raise DealPermissionError("Kamu tidak memiliki akses ke transaksi ini.")
    return role


def require_role(deal, user, expected_role):
    role = require_participant(deal, user)
    if role != expected_role:
        label = DealRole(expected_role).label.lower()
        raise DealPermissionError(f"Tindakan ini hanya dapat dilakukan oleh {label}.")
    return role


def require_revision_author(deal, user):
    role = require_participant(deal, user)
    is_buyer_draft = (
        role == DealRole.BUYER
        and deal.status == DealStatus.DRAFT
        and deal.seller_id is None
    )
    if role != DealRole.SELLER and not is_buyer_draft:
        raise DealPermissionError("Tindakan ini hanya dapat dilakukan oleh penjual.")
    return role