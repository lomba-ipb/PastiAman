from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.deals.models import (
    Approval,
    ConditionRevision,
    Deal,
    DealInvitation,
    DealQuestion,
    DealRole,
    DealStatus,
)
from apps.deals.permissions import (
    DealPermissionError,
    DealStateError,
    InvitationError,
    require_authenticated,
    require_participant,
    require_revision_author,
    require_role,
)
from apps.evidence.models import RevisionEvidence

INVITABLE_STATUSES = {DealStatus.DRAFT, DealStatus.REVIEWING}
EDITABLE_STATUSES = {DealStatus.DRAFT, DealStatus.REVIEWING, DealStatus.AGREED}
CANCELLABLE_STATUSES = {DealStatus.DRAFT, DealStatus.REVIEWING, DealStatus.AGREED}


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

    invite_ref = (
        DealInvitation.objects.filter(token=cleaned_token)
        .values("pk", "deal_id")
        .first()
    )
    if invite_ref is None:
        raise InvitationError("Tautan undangan tidak ditemukan atau tidak berlaku.")

    try:
        deal = Deal.objects.select_for_update().get(pk=invite_ref["deal_id"])
        invitation = DealInvitation.objects.select_for_update().get(
            pk=invite_ref["pk"]
        )
    except (Deal.DoesNotExist, DealInvitation.DoesNotExist) as exc:
        raise InvitationError("Tautan undangan tidak ditemukan atau tidak berlaku.") from exc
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

@transaction.atomic
def create_revision(
    *,
    deal,
    actor,
    item_name,
    item_size="",
    price=None,
    description="",
    known_defects="",
    shipping_terms="",
):
    require_participant(deal, actor)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
    require_revision_author(locked_deal, actor)
    if locked_deal.status not in EDITABLE_STATUSES:
        raise DealStateError("Detail barang tidak dapat diubah pada status ini.")

    cleaned_name = (item_name or "").strip()
    if not cleaned_name:
        raise DealStateError("Nama barang wajib diisi.")
    if price is not None and price < 0:
        raise DealStateError("Harga barang tidak boleh negatif.")

    latest = locked_deal.latest_revision
    next_version = (latest.version + 1) if latest else 1
    revision = ConditionRevision.objects.create(
        deal=locked_deal,
        version=next_version,
        item_name=cleaned_name,
        item_size=(item_size or "").strip(),
        price=price,
        description=(description or "").strip(),
        known_defects=(known_defects or "").strip(),
        shipping_terms=(shipping_terms or "").strip(),
        created_by=actor,
    )
    if latest is not None:
        carried_links = [
            RevisionEvidence(revision=revision, photo_id=link.photo_id, angle=link.angle)
            for link in RevisionEvidence.objects.filter(revision=latest)
        ]
        if carried_links:
            RevisionEvidence.objects.bulk_create(carried_links)

    if locked_deal.status == DealStatus.AGREED:
        locked_deal.status = DealStatus.REVIEWING
        locked_deal.save(update_fields=["status", "updated_at"])
    return revision


@transaction.atomic
def ask_question(*, deal, revision, actor, question_text, photo_label=""):
    require_participant(deal, actor)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)

    if locked_deal.status != DealStatus.REVIEWING:
        raise DealStateError("Pertanyaan hanya bisa dikirim saat tahap peninjauan.")
    if revision.deal_id != locked_deal.pk or revision != locked_deal.latest_revision:
        raise DealStateError("Pertanyaan harus mengacu pada versi kondisi terbaru.")

    cleaned = (question_text or "").strip()
    if not cleaned:
        raise DealStateError("Isi pertanyaan tidak boleh kosong.")

    return DealQuestion.objects.create(
        deal=locked_deal,
        revision=revision,
        asked_by=actor,
        photo_label=(photo_label or "").strip(),
        question_text=cleaned,
    )


@transaction.atomic
def answer_question(*, question, actor, answer_text, new_revision_data=None):
    deal_id = (
        DealQuestion.objects.filter(pk=question.pk)
        .values_list("deal_id", flat=True)
        .get()
    )
    locked_deal = Deal.objects.select_for_update().get(pk=deal_id)
    locked_question = DealQuestion.objects.select_for_update().get(
        pk=question.pk, deal=locked_deal
    )
    require_participant(locked_deal, actor)

    if locked_question.asked_by_id == actor.id:
        raise DealPermissionError("Kamu tidak dapat menjawab pertanyaanmu sendiri.")
    if locked_deal.status != DealStatus.REVIEWING:
        raise DealStateError("Pertanyaan hanya bisa dijawab saat tahap peninjauan.")
    if locked_question.is_answered:
        raise DealStateError("Pertanyaan ini sudah dijawab.")

    cleaned = (answer_text or "").strip()
    if not cleaned:
        raise DealStateError("Isi jawaban tidak boleh kosong.")

    resulting_revision = None
    if new_revision_data is not None:
        resulting_revision = create_revision(
            deal=locked_deal,
            actor=actor,
            **new_revision_data,
        )

    locked_question.answer_text = cleaned
    locked_question.answered_by = actor
    locked_question.answered_at = timezone.now()
    locked_question.resulting_revision = resulting_revision
    locked_question.save(
        update_fields=[
            "answer_text",
            "answered_by",
            "answered_at",
            "resulting_revision",
        ]
    )
    return locked_question


@transaction.atomic
def approve_revision(*, deal, revision, actor, acknowledged_limitations=True):
    actor_role = require_participant(deal, actor)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)

    if locked_deal.status == DealStatus.DRAFT and actor_role != DealRole.SELLER:
        raise DealStateError(
            "Pembeli baru dapat menyetujui kondisi setelah penjual bergabung."
        )
    if locked_deal.status not in INVITABLE_STATUSES | {DealStatus.AGREED}:
        raise DealStateError("Persetujuan tidak tersedia pada status transaksi ini.")
    if revision.deal_id != locked_deal.pk or revision != locked_deal.latest_revision:
        raise DealStateError("Versi ini sudah tergantikan oleh versi yang lebih baru.")
    if not acknowledged_limitations:
        raise DealStateError(
            "Centang pernyataan penerimaan kondisi dan batas pemeriksaan terlebih dahulu."
        )
    if locked_deal.status == DealStatus.AGREED:
        existing = Approval.objects.filter(
            revision=revision, role=actor_role
        ).first()
        if existing is not None:
            return existing
        raise DealStateError("Persetujuan tidak tersedia pada status transaksi ini.")
    if locked_deal.questions.filter(
        revision=revision, answered_at__isnull=True
    ).exists():
        raise DealStateError(
            "Masih ada pertanyaan terbuka pada versi ini. Jawab terlebih dahulu."
        )

    approval, _ = Approval.objects.get_or_create(
        revision=revision,
        role=actor_role,
        defaults={
            "user": actor,
            "acknowledged_limitations": True,
        },
    )

    if (
        locked_deal.seller_id
        and locked_deal.buyer_id
        and revision.is_mutually_approved()
    ):
        locked_deal.status = DealStatus.AGREED
        locked_deal.save(update_fields=["status", "updated_at"])
    return approval


@transaction.atomic
def mark_shipped(*, deal, actor):
    require_role(deal, actor, DealRole.SELLER)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
    latest = locked_deal.latest_revision

    if locked_deal.status != DealStatus.AGREED or not latest or not latest.is_mutually_approved():
        raise DealStateError(
            "Pengiriman hanya bisa dicatat setelah kedua pihak menyetujui versi yang sama."
        )

    now = timezone.now()
    locked_deal.locked_revision = latest
    locked_deal.shipped_at = now
    locked_deal.status = DealStatus.SHIPPED
    locked_deal.save(
        update_fields=["locked_revision", "shipped_at", "status", "updated_at"]
    )
    DealInvitation.objects.filter(
        deal=locked_deal, accepted_at__isnull=True, revoked_at__isnull=True
    ).update(revoked_at=now)
    return locked_deal


@transaction.atomic
def mark_delivered(*, deal, actor):
    require_role(deal, actor, DealRole.BUYER)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
    if locked_deal.status != DealStatus.SHIPPED:
        raise DealStateError("Penerimaan hanya bisa dicatat saat paket dalam pengiriman.")

    locked_deal.delivered_at = timezone.now()
    locked_deal.status = DealStatus.DELIVERED
    locked_deal.save(update_fields=["delivered_at", "status", "updated_at"])
    return locked_deal


@transaction.atomic
def confirm_item_matches(*, deal, actor):
    require_role(deal, actor, DealRole.BUYER)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
    if locked_deal.status != DealStatus.DELIVERED:
        raise DealStateError("Konfirmasi selesai hanya tersedia setelah paket diterima.")

    locked_deal.completed_at = timezone.now()
    locked_deal.status = DealStatus.COMPLETED
    locked_deal.save(update_fields=["completed_at", "status", "updated_at"])
    return locked_deal


@transaction.atomic
def cancel_deal(*, deal, actor):
    require_participant(deal, actor)
    locked_deal = Deal.objects.select_for_update().get(pk=deal.pk)
    if locked_deal.status not in CANCELLABLE_STATUSES:
        raise DealStateError("Transaksi tidak dapat dibatalkan setelah pengiriman tercatat.")

    now = timezone.now()
    locked_deal.cancelled_at = now
    locked_deal.status = DealStatus.CANCELLED
    locked_deal.save(update_fields=["cancelled_at", "status", "updated_at"])
    DealInvitation.objects.filter(
        deal=locked_deal, accepted_at__isnull=True, revoked_at__isnull=True
    ).update(revoked_at=now)
    return locked_deal