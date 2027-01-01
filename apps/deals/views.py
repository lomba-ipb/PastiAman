from urllib.parse import urlparse

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.deals.forms import DealDraftForm
from apps.deals.models import Deal, DealInvitation, DealRole
from apps.deals.permissions import DealError, DealPermissionError, require_participant
from apps.deals.services import INVITABLE_STATUSES, accept_invitation, create_deal, issue_invitation

def _display_name(user):
    if not user or not user.is_authenticated:
        return ""
    return user.first_name or user.get_username()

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

    return render(
        request,
        "deals/room.html",
        {
            "deal": deal,
            "role": role,
            "revision": revision,
            "revisions": deal.revisions.all(),
            "approvals": revision.approvals.select_related("user") if revision else [],
            "questions": deal.questions.select_related(
                "asked_by", "answered_by", "revision"
            ),
            "active_invite": active_invite,
            "invite_url": invite_url,
            "can_invite": can_invite,
            "missing_role_label": "Pembeli" if deal.buyer_id is None else "Penjual",
            "display_name": _display_name(request.user),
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
            login_url = reverse("accounts:login")
            return redirect(f"{login_url}?next={request.path}")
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