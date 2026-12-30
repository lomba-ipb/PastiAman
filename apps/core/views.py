from django.conf import settings
from django.shortcuts import redirect, render


def _can_open_homepage(request):
    # Remove the local preview before replacing the examples with private data.
    local_preview = settings.DEBUG and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
    return local_preview or request.user.is_authenticated


def landing(request):
    return render(request, "core/landing.html", {"can_open_homepage": _can_open_homepage(request)})


def homepage(request):
    if not _can_open_homepage(request):
        return redirect("landing")

    return render(request, "core/homepage.html", {"display_name": "Rani"})
