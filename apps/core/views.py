from collections import Counter

from django.conf import settings
from django.db.models import Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.deals.models import Deal, DealStatus

EXAMPLE_TRANSACTIONS = (
    {
        "name": "Nike Air Force 1", "price": "Rp650.000", "image": "shoes",
        "role": "seller", "partner": "Jehezkiel", "updated": "10 menit lalu",
        "status": "Menunggu pembeli", "state": "waiting", "url": "",
    },
    {
        "name": "Fujifilm X-T30", "price": "Rp8.500.000", "image": "camera",
        "role": "buyer", "partner": "Nicco", "updated": "2 jam lalu",
        "status": "Dalam pengiriman", "state": "shipping", "url": "",
    },
    {
        "name": "Kemeja Oxford Biru", "price": "Rp175.000", "image": "shirt",
        "role": "seller", "partner": "Alfan", "updated": "Kemarin",
        "status": "Draf pribadi", "state": "draft", "url": "",
    },
)

STATE_BY_STATUS = {
    DealStatus.DRAFT: "draft",
    DealStatus.REVIEWING: "waiting",
    DealStatus.AGREED: "waiting",
    DealStatus.SHIPPED: "shipping",
    DealStatus.DELIVERED: "shipping",
    DealStatus.COMPLETED: "shipping",
    DealStatus.DISPUTED: "waiting",
    DealStatus.CANCELLED: "draft",
}

def _can_open_homepage(request):
    # Remove the local preview before replacing the examples with private data.
    local_preview = settings.DEBUG and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
    return local_preview or request.user.is_authenticated

def _format_price(price):
    if price is None:
        return "Harga belum dicatat"
    return f"Rp{int(price):,}".replace(",", ".")

def _user_transactions(user):
    deals = (
        Deal.objects.filter(Q(seller=user) | Q(buyer=user))
        .select_related("seller", "buyer")
        .prefetch_related("revisions")
        .order_by("-updated_at")
    )
    items = []
    for deal in deals:
        revisions = list(deal.revisions.all())
        rev = revisions[-1] if revisions else None
        role = "seller" if deal.seller_id == user.id else "buyer"
        partner_user = deal.buyer if role == "seller" else deal.seller
        partner = (
            partner_user.first_name or partner_user.get_username()
            if partner_user
            else ""
        )
        items.append({
            "name": rev.item_name if rev else "Transaksi baru",
            "price": _format_price(rev.price) if rev else "Harga belum dicatat",
            "image": "",
            "role": role,
            "partner": partner,
            "updated": timezone.localtime(deal.updated_at).strftime("%d %b %Y, %H:%M"),
            "status": deal.get_status_display(),
            "state": STATE_BY_STATUS.get(deal.status, "draft"),
            "url": reverse("deals:detail", args=[deal.id]),
        })
    return items

def landing(request):
    return render(request, "core/landing/index.html", {"can_open_homepage": _can_open_homepage(request)})

def homepage(request):
    if not _can_open_homepage(request):
        return redirect("landing")

    user = request.user
    display_name = "Rani"
    profile = None
    if user.is_authenticated:
        display_name = user.get_full_name().strip() or user.get_username()
        profile = getattr(user, "profile", None)
        transactions = _user_transactions(user)
    else:
        transactions = EXAMPLE_TRANSACTIONS

    counts = Counter(item["role"] for item in transactions)
    return render(request, "core/homepage/index.html", {
        "display_name": display_name,
        "profile": profile,
        "transactions": transactions,
        "filters": [
            ("all", "Semua", counts.total()),
            ("seller", "Penjual", counts["seller"]),
            ("buyer", "Pembeli", counts["buyer"]),
        ],
    })