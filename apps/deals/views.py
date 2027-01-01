from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render

from apps.deals.forms import DealDraftForm
from apps.deals.models import Deal, DealRole
from apps.deals.permissions import DealError, DealPermissionError, require_participant
from apps.deals.services import create_deal


def _display_name(user):
    if not user or not user.is_authenticated:
        return ""
    return user.first_name or user.get_username()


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
    return render(
        request,
        "deals/room.html",
        {
            "deal": deal,
            "role": role,
            "revision": revision,
            "revisions": deal.revisions.all(),
            "approvals": revision.approvals.select_related("user") if revision else [],
            "questions": deal.questions.select_related("asked_by", "answered_by", "revision"),
            "display_name": _display_name(request.user),
        },
    )