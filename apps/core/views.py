from collections import Counter

from django.conf import settings
from django.shortcuts import redirect, render


EXAMPLE_TRANSACTIONS = (
    {
        "name": "Nike Air Force 1", "price": "Rp650.000", "image": "shoes",
        "role": "seller", "partner": "Jehezkiel", "updated": "10 menit lalu",
        "status": "Menunggu pembeli", "state": "waiting",
    },
    {
        "name": "Fujifilm X-T30", "price": "Rp8.500.000", "image": "camera",
        "role": "buyer", "partner": "Nicco", "updated": "2 jam lalu",
        "status": "Dalam pengiriman", "state": "shipping",
    },
    {
        "name": "Kemeja Oxford Biru", "price": "Rp175.000", "image": "shirt",
        "role": "seller", "partner": "Alfan", "updated": "Kemarin",
        "status": "Draf pribadi", "state": "draft",
    },
)


def _can_open_homepage(request):
    # Remove the local preview before replacing the examples with private data.
    local_preview = settings.DEBUG and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
    return local_preview or request.user.is_authenticated


def landing(request):
    return render(request, "core/landing/index.html", {"can_open_homepage": _can_open_homepage(request)})


def homepage(request):
    if not _can_open_homepage(request):
        return redirect("landing")

    counts = Counter(item["role"] for item in EXAMPLE_TRANSACTIONS)
    user = request.user
    display_name = (
        user.get_full_name().strip() or user.get_username()
        if user.is_authenticated else "Rani"
    )
    profile = (
        getattr(user, "profile", None)
        if user.is_authenticated else None
    )
    return render(request, "core/homepage/index.html", {
        "display_name": display_name,
        "profile": profile,
        "transactions": EXAMPLE_TRANSACTIONS,
        "filters": [
            ("all", "Semua", counts.total()),
            ("seller", "Penjual", counts["seller"]),
            ("buyer", "Pembeli", counts["buyer"]),
        ],
    })
