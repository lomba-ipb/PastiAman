from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.deals.models import (
    ConditionRevision,
    Deal,
    DealInvitation,
    DealRole,
    DealStatus,
)
from apps.deals.permissions import (
    DealStateError,
    InvitationError,
    require_authenticated,
    require_participant,
)

INVITABLE_STATUSES = {DealStatus.DRAFT, DealStatus.REVIEWING}


@transaction.atomic
def create_deal(
    *,
    actor,
    creator_role,
    item_name,
    item_size="",
    price=None,
    description="",
    known_defects="",
    shipping_terms="",
):
    require_authenticated(actor)
    if creator_role not in (DealRole.SELLER, DealRole.BUYER):
        raise DealStateError("Peran pembuat transaksi tidak valid.")

    cleaned_name = (item_name or "").strip()
    if not cleaned_name:
        raise DealStateError("Nama barang wajib diisi.")
    if price is not None and price < 0:
        raise DealStateError("Harga barang tidak boleh negatif.")

    deal_kwargs = {
        "created_by": actor,
        "status": DealStatus.DRAFT,
        "seller": actor if creator_role == DealRole.SELLER else None,
        "buyer": actor if creator_role == DealRole.BUYER else None,
    }
    deal = Deal.objects.create(**deal_kwargs)
    revision = ConditionRevision.objects.create(
        deal=deal,
        version=1,
        item_name=cleaned_name,
        item_size=(item_size or "").strip(),
        price=price,
        description=(description or "").strip(),
        known_defects=(known_defects or "").strip(),
        shipping_terms=(shipping_terms or "").strip(),
        created_by=actor,
    )
    return deal, revision


@transaction.atomic
def issue_invitation(*, deal, actor, target_role=None, ttl_hours=24):
    actor_role = require_participant(deal, actor)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)

    if locked_deal.status not in INVITABLE_STATUSES:
        raise DealStateError("Undangan tidak dapat dibuat pada status transaksi ini.")

    inferred_role = (
        DealRole.BUYER if actor_role == DealRole.SELLER else DealRole.SELLER
    )
    role_to_invite = target_role or inferred_role

    if role_to_invite not in (DealRole.SELLER, DealRole.BUYER):
        raise InvitationError("Peran tujuan undangan tidak valid.")
    if role_to_invite == actor_role:
        raise InvitationError("Tidak dapat membuat undangan untuk peranmu sendiri.")

    slot_taken = (
        locked_deal.buyer_id is not None
        if role_to_invite == DealRole.BUYER
        else locked_deal.seller_id is not None
    )
    if slot_taken:
        raise DealStateError("Pihak tujuan pada transaksi ini sudah bergabung.")

    if ttl_hours <= 0:
        raise InvitationError("Batas waktu undangan harus lebih dari 0 jam.")

    now = timezone.now()
    DealInvitation.objects.filter(
        deal=locked_deal,
        target_role=role_to_invite,
        accepted_at__isnull=True,
        revoked_at__isnull=True,
    ).update(revoked_at=now)

    return DealInvitation.objects.create(
        deal=locked_deal,
        target_role=role_to_invite,
        created_by=actor,
        expires_at=now + timedelta(hours=ttl_hours),
    )


@transaction.atomic
def accept_invitation(*, token, actor):
    require_authenticated(actor)
    cleaned_token = (token or "").strip()
    if not cleaned_token:
        raise InvitationError("Tautan undangan tidak berlaku.")

    try:
        invitation = (
            DealInvitation.objects.select_for_update()
            .select_related("deal")
            .get(token=cleaned_token)
        )
    except DealInvitation.DoesNotExist as exc:
        raise InvitationError("Tautan undangan tidak ditemukan atau tidak berlaku.") from exc

    deal = Deal.objects.select_for_update().get(pk=invitation.deal_id)
    if deal.is_participant(actor):
        raise InvitationError("Kamu sudah tergabung di transaksi ini.")
    if deal.status not in INVITABLE_STATUSES:
        raise DealStateError("Transaksi ini sudah tidak menerima anggota baru.")

    now = timezone.now()
    updated_invite = DealInvitation.objects.filter(
        pk=invitation.pk,
        accepted_at__isnull=True,
        revoked_at__isnull=True,
        expires_at__gt=now,
    ).update(accepted_by=actor, accepted_at=now)
    if updated_invite != 1:
        raise InvitationError("Tautan undangan sudah digunakan atau kedaluwarsa.")

    slot_field = "buyer" if invitation.target_role == DealRole.BUYER else "seller"
    updated_deal = Deal.objects.filter(
        pk=deal.pk,
        **{f"{slot_field}__isnull": True},
    ).update(
        **{slot_field: actor},
        status=DealStatus.REVIEWING,
        updated_at=now,
    )
    if updated_deal != 1:
        raise InvitationError("Pihak tujuan pada transaksi ini sudah terisi.")

    deal.refresh_from_db()
    return deal