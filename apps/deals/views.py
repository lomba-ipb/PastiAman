from urllib.parse import urlparse

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.deals.forms import (
    DealAnswerForm,
    DealDraftForm,
    DealQuestionForm,
    DealRevisionForm,
)
from apps.deals.models import (
    ConditionRevision,
    Deal,
    DealInvitation,
    DealQuestion,
    DealRole,
    DealStatus,
)
from apps.deals.permissions import (
    DealError,
    DealPermissionError,
    require_participant,
    require_revision_author,
)
from apps.deals.services import (
    CANCELLABLE_STATUSES,
    EDITABLE_STATUSES,
    INVITABLE_STATUSES,
    accept_invitation,
    answer_question,
    approve_revision,
    ask_question,
    cancel_deal,
    confirm_item_matches,
    create_deal,
    create_revision,
    issue_invitation,
    mark_delivered,
    mark_shipped,
)
from apps.evidence.angles import get_angle_label
from apps.evidence.permissions import POSTSELL_UPLOAD_STATUSES, PRESELL_UPLOAD_STATUSES
from apps.evidence.selectors import (
    get_delivery_comparison_slots,
    get_postsell_evidence_slots,
    get_presell_evidence_slots,
)

TRANSITION_ACTIONS = {
    "ship": (mark_shipped, "Pengiriman berhasil dicatat."),
    "deliver": (mark_delivered, "Penerimaan paket berhasil dicatat."),
    "complete": (confirm_item_matches, "Transaksi selesai. Barang dinyatakan sesuai."),
    "cancel": (cancel_deal, "Transaksi berhasil dibatalkan."),
}

def _display_name(user):
    if not user or not user.is_authenticated:
        return ""
    return user.first_name or user.get_username()

def _format_rupiah(price):
    if price is None:
        return "Harga belum dicatat"
    return f"Rp{int(price):,}".replace(",", ".")

def _build_ad_description(revision):
    if not revision:
        return ""
    header = [revision.item_name]
    if revision.item_size:
        header.append(f"ukuran {revision.item_size}")
    if revision.price is not None:
        header.append(_format_rupiah(revision.price))
    parts = [", ".join(header) + "."]
    if revision.known_defects:
        parts.append(revision.known_defects.rstrip(".") + ".")
    if revision.shipping_terms:
        parts.append(revision.shipping_terms.rstrip(".") + ".")
    return " ".join(parts)

MAX_INT64 = (1 << 63) - 1

def _parse_revision_id(raw_value):
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    try:
        revision_pk = int(cleaned)
    except (TypeError, ValueError):
        return None
    if not (0 < revision_pk <= MAX_INT64):
        return None
    return revision_pk

def _extract_invite_token(raw_value):
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return ""
    path = urlparse(cleaned).path if "://" in cleaned or "/" in cleaned else cleaned
    segments = [part for part in path.split("/") if part]
    return segments[-1] if segments else ""

@login_required
def deal_create(request):
    role_param = request.GET.get("role", DealRole.SELLER)
    creator_role = role_param if role_param in DealRole.values else DealRole.SELLER

    if request.method == "POST":
        form = DealDraftForm(request.POST)
        if form.is_valid():
            try:
                deal, _ = create_deal(actor=request.user, **form.cleaned_data)
            except DealError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Draf transaksi berhasil dibuat.")
                return redirect("deals:detail", deal_id=deal.id)
        creator_role = request.POST.get("creator_role", creator_role)
    else:
        form = DealDraftForm(initial={"creator_role": creator_role})

    return render(
        request,
        "deals/create.html",
        {
            "form": form,
            "creator_role": creator_role,
            "is_buyer_flow": creator_role == DealRole.BUYER,
            "display_name": _display_name(request.user),
        },
    )

@login_required
def deal_detail(request, deal_id):
    deal = get_object_or_404(
        Deal.objects.select_related("seller", "buyer", "locked_revision"),
        pk=deal_id,
    )
    try:
        role = require_participant(deal, request.user)
    except DealPermissionError:
        return HttpResponseForbidden("Kamu tidak memiliki akses ke transaksi ini.")

    revision = deal.latest_revision
    approvals = list(revision.approvals.select_related("user")) if revision else []
    approved_roles = {a.role for a in approvals}
    questions = list(
        deal.questions.select_related(
            "asked_by", "answered_by", "revision", "resulting_revision"
        )
    )
    has_open_questions = bool(
        revision
        and any(q.revision_id == revision.pk and not q.is_answered for q in questions)
    )
    active_invite = deal.invitations.filter(
        accepted_at__isnull=True,
        revoked_at__isnull=True,
        expires_at__gt=timezone.now(),
    ).first()
    invite_url = (
        request.build_absolute_uri(
            reverse("deals:invite_detail", args=[active_invite.token])
        )
        if active_invite
        else ""
    )
    can_invite = (
        deal.seller_id is None or deal.buyer_id is None
    ) and deal.status in INVITABLE_STATUSES
    is_seller = role == DealRole.SELLER
    is_buyer = role == DealRole.BUYER
    partner = deal.buyer if is_seller else deal.seller
    revision_initial = (
        {
            "item_name": revision.item_name,
            "item_size": revision.item_size,
            "price": revision.price,
            "description": revision.description,
            "known_defects": revision.known_defects,
            "shipping_terms": revision.shipping_terms,
        }
        if revision
        else {}
    )

    if deal.status == DealStatus.DRAFT:
        if is_seller and role not in approved_roles:
            room_stage = "a4_review"
        else:
            room_stage = "a5_invite"
    else:
        room_stage = "room"

    presell_evidence = (
        get_presell_evidence_slots(deal=deal, revision=revision, actor=request.user)
        if revision
        else None
    )
    cover_photo = (
        next(
            (slot.photo for slot in presell_evidence.guided_slots if slot.photo),
            presell_evidence.closeups[0] if presell_evidence.closeups else None,
        )
        if presell_evidence
        else None
    )
    can_manage_presell_photos = (
        is_seller and deal.status in PRESELL_UPLOAD_STATUSES and revision is not None
    )
    presell_change_creates_revision = bool(
        can_manage_presell_photos
        and (
            deal.status == DealStatus.AGREED
            or bool(approvals)
            or any(q.revision_id == revision.pk for q in questions)
        )
    )
    show_postsell_evidence = (
        deal.status in {DealStatus.DELIVERED, DealStatus.COMPLETED, DealStatus.DISPUTED}
        and deal.locked_revision is not None
    )
    postsell_evidence = (
        get_postsell_evidence_slots(deal=deal, actor=request.user)
        if show_postsell_evidence
        else None
    )
    delivery_comparison_slots = (
        get_delivery_comparison_slots(deal=deal, actor=request.user)
        if show_postsell_evidence
        else ()
    )
    can_upload_postsell_photos = (
        is_buyer
        and deal.status in POSTSELL_UPLOAD_STATUSES
        and deal.locked_revision is not None
    )

    return render(
        request,
        "deals/room.html",
        {
            "deal": deal,
            "role": role,
            "is_seller": is_seller,
            "is_buyer": is_buyer,
            "partner_name": _display_name(partner) if partner else "",
            "revision": revision,
            "revisions": deal.revisions.all(),
            "approvals": approvals,
            "seller_approved": DealRole.SELLER in approved_roles,
            "buyer_approved": DealRole.BUYER in approved_roles,
            "user_approved": role in approved_roles,
            "questions": questions,
            "has_open_questions": has_open_questions,
            "question_form": DealQuestionForm(),
            "revision_form": DealRevisionForm(initial=revision_initial),
            "active_invite": active_invite,
            "invite_url": invite_url,
            "can_invite": can_invite,
            "can_revise": (
                (is_seller and deal.status in EDITABLE_STATUSES)
                or (is_buyer and deal.status == DealStatus.DRAFT and deal.seller_id is None)
            ),
            "can_ask": deal.status == DealStatus.REVIEWING and revision is not None,
            "can_answer": deal.status == DealStatus.REVIEWING,
            "can_approve": (
                (
                    deal.status == DealStatus.REVIEWING
                    or (deal.status == DealStatus.DRAFT and is_seller)
                )
                and revision is not None
                and role not in approved_roles
                and not has_open_questions
            ),
            "can_ship": is_seller and deal.status == DealStatus.AGREED,
            "can_deliver": is_buyer and deal.status == DealStatus.SHIPPED,
            "can_complete": is_buyer and deal.status == DealStatus.DELIVERED,
            "can_cancel": deal.status in CANCELLABLE_STATUSES,
            "missing_role_label": "Pembeli" if deal.buyer_id is None else "Penjual",
            "display_name": _display_name(request.user),
            "room_stage": room_stage,
            "formatted_price": _format_rupiah(revision.price) if revision else "Harga belum dicatat",
            "ad_description": _build_ad_description(revision),
            "presell_evidence": presell_evidence,
            "cover_photo": cover_photo,
            "cover_photo_label": get_angle_label(cover_photo.angle) if cover_photo else "",
            "can_manage_presell_photos": can_manage_presell_photos,
            "presell_change_creates_revision": presell_change_creates_revision,
            "postsell_evidence": postsell_evidence,
            "delivery_comparison_slots": delivery_comparison_slots,
            "can_upload_postsell_photos": can_upload_postsell_photos,
        },
    )

@login_required
@require_POST
def deal_issue_invitation(request, deal_id):
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        issue_invitation(deal=deal, actor=request.user)
    except DealPermissionError:
        return HttpResponseForbidden("Kamu tidak memiliki akses ke transaksi ini.")
    except DealError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Tautan undangan siap dibagikan.")
    return redirect("deals:detail", deal_id=deal.id)

def invite_open(request):
    error = ""
    raw_code = ""
    if request.method == "POST":
        raw_code = request.POST.get("invite_code", "")
        token = _extract_invite_token(raw_code)
        if token:
            return redirect("deals:invite_detail", token=token)
        error = "Masukkan tautan atau kode undangan terlebih dahulu."

    return render(
        request,
        "deals/invite_open.html",
        {
            "error": error,
            "raw_code": raw_code,
            "display_name": _display_name(request.user),
        },
    )

def invite_detail(request, token):
    invitation = (
        DealInvitation.objects.select_related(
            "deal", "created_by", "deal__seller", "deal__buyer"
        )
        .filter(token=token)
        .first()
    )

    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path(), reverse("accounts:login"))
        try:
            deal = accept_invitation(token=token, actor=request.user)
        except DealError as exc:
            messages.error(request, str(exc))
            return redirect("deals:invite_detail", token=token)
        messages.success(request, "Kamu berhasil bergabung ke ruang transaksi.")
        return redirect("deals:detail", deal_id=deal.id)

    invalid_reason = ""
    status_code = 200
    if invitation is None:
        status_code = 404
        invalid_reason = "Tautan undangan tidak ditemukan atau kode salah."
    elif invitation.is_used():
        status_code = 410
        invalid_reason = "Tautan undangan ini sudah digunakan."
    elif invitation.is_revoked():
        status_code = 410
        invalid_reason = "Tautan undangan ini sudah diganti dengan tautan baru."
    elif invitation.is_expired():
        status_code = 410
        invalid_reason = "Tautan undangan ini sudah melewati batas waktu 24 jam."
    elif invitation.deal.status not in INVITABLE_STATUSES:
        status_code = 410
        invalid_reason = "Transaksi ini sudah tidak menerima anggota baru."

    participant_deal_id = (
        invitation.deal_id
        if invitation and invitation.deal.is_participant(request.user)
        else None
    )
    revision = invitation.deal.latest_revision if invitation and not invalid_reason else None

    return render(
        request,
        "deals/invite.html",
        {
            "invalid_reason": invalid_reason,
            "inviter_name": _display_name(invitation.created_by) if invitation else "",
            "target_role_label": (
                invitation.get_target_role_display() if invitation else ""
            ),
            "item_name": revision.item_name if revision else "",
            "expires_at": invitation.expires_at if invitation else None,
            "participant_deal_id": participant_deal_id,
            "display_name": _display_name(request.user),
        },
        status=status_code,
    )

@login_required
@require_POST
def deal_create_revision(request, deal_id):
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        require_revision_author(deal, request.user)
        form = DealRevisionForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Periksa kembali detail kondisi barang.")
            return redirect("deals:detail", deal_id=deal.id)
        revision = create_revision(deal=deal, actor=request.user, **form.cleaned_data)
    except DealPermissionError as exc:
        return HttpResponseForbidden(str(exc))
    except DealError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Versi {revision.version} berhasil disimpan. Kedua pihak perlu menyetujui ulang.",
        )
    return redirect("deals:detail", deal_id=deal.id)

@login_required
@require_POST
def deal_ask_question(request, deal_id):
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        require_participant(deal, request.user)
    except DealPermissionError as exc:
        return HttpResponseForbidden(str(exc))

    revision_pk = _parse_revision_id(request.POST.get("revision_id"))
    if revision_pk is None:
        messages.error(
            request,
            "Versi kondisi tidak valid. Muat ulang halaman lalu coba lagi.",
        )
        return redirect("deals:detail", deal_id=deal.id)
    revision = get_object_or_404(ConditionRevision, pk=revision_pk, deal=deal)
    form = DealQuestionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Isi pertanyaan tidak boleh kosong.")
        return redirect("deals:detail", deal_id=deal.id)

    try:
        ask_question(
            deal=deal,
            revision=revision,
            actor=request.user,
            **form.cleaned_data,
        )
    except DealError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Pertanyaan berhasil dikirim.")
    return redirect("deals:detail", deal_id=deal.id)

@login_required
@require_POST
def deal_answer_question(request, deal_id, question_id):
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        require_participant(deal, request.user)
    except DealPermissionError as exc:
        return HttpResponseForbidden(str(exc))

    question = get_object_or_404(DealQuestion, pk=question_id, deal=deal)
    form = DealAnswerForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Isi jawaban tidak boleh kosong.")
        return redirect("deals:detail", deal_id=deal.id)

    new_revision_data = None
    if request.POST.get("with_revision") == "1":
        rev_form = DealRevisionForm(request.POST)
        if not rev_form.is_valid():
            messages.error(request, "Periksa kembali data revisi baru.")
            return redirect("deals:detail", deal_id=deal.id)
        new_revision_data = rev_form.cleaned_data

    try:
        answer_question(
            question=question,
            actor=request.user,
            answer_text=form.cleaned_data["answer_text"],
            new_revision_data=new_revision_data,
        )
    except DealPermissionError as exc:
        return HttpResponseForbidden(str(exc))
    except DealError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Jawaban berhasil dikirim.")
    return redirect("deals:detail", deal_id=deal.id)

@login_required
@require_POST
def deal_approve_revision(request, deal_id):
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        require_participant(deal, request.user)
    except DealPermissionError as exc:
        return HttpResponseForbidden(str(exc))

    revision_pk = _parse_revision_id(request.POST.get("revision_id"))
    if revision_pk is None:
        messages.error(
            request,
            "Versi kondisi tidak valid. Muat ulang halaman lalu coba lagi.",
        )
        return redirect("deals:detail", deal_id=deal.id)
    revision = get_object_or_404(ConditionRevision, pk=revision_pk, deal=deal)

    acknowledged = request.POST.get("acknowledged_limitations") in {"on", "true", "1"}
    try:
        approve_revision(
            deal=deal,
            revision=revision,
            actor=request.user,
            acknowledged_limitations=acknowledged,
        )
    except DealError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Persetujuan untuk Versi {revision.version} tercatat.")
    return redirect("deals:detail", deal_id=deal.id)

@login_required
@require_POST
def deal_transition(request, deal_id, action):
    if action not in TRANSITION_ACTIONS:
        raise Http404("Aksi transaksi tidak dikenal.")
    deal = get_object_or_404(Deal, pk=deal_id)
    service_fn, success_msg = TRANSITION_ACTIONS[action]
    try:
        service_fn(deal=deal, actor=request.user)
    except DealPermissionError as exc:
        return HttpResponseForbidden(str(exc))
    except DealError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, success_msg)
    return redirect("deals:detail", deal_id=deal.id)