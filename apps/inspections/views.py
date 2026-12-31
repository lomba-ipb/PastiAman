from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.http import FileResponse, HttpResponseNotFound
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .presentation import persisted_context
from .preview import PLAYABLE, SCENARIOS, preview_context
from .schemas import InspectionPhoto


@dataclass(frozen=True)
class PresellAccess:
    run_id: UUID
    deal_id: str
    revision_id: str
    photos: tuple[InspectionPhoto, ...]
    product_name: str
    photo_urls: dict[str, str]


@never_cache
@require_safe
def saved_result(request, run_id, *, authorize, load_rows, fragment=False):
    """Require server-provided permission and read functions for both routes."""
    if not request.user.is_authenticated:
        return HttpResponseNotFound()
    try:
        access = authorize(request.user, run_id)
        if access is None or access.run_id != run_id:
            return HttpResponseNotFound()
        row, steps = load_rows(access)
        context = persisted_context(
            row, steps, run_id=run_id, deal_id=access.deal_id, revision_id=access.revision_id,
            photos=access.photos, product_name=access.product_name, photo_urls=None if fragment else access.photo_urls,
        )
    except (ObjectDoesNotExist, PermissionDenied, ValueError):
        return HttpResponseNotFound()

    context["saved"] = True
    if context["timeline"]["status"] in {"PENDING", "IN_PROGRESS", "RETRY_PENDING"}:
        context["refresh_url"] = reverse("saved-progress", args=[run_id])
    template = "inspections/index.html#snapshot" if fragment else "inspections/index.html"
    return render(request, template, context)


_PHOTOS = {"intact": "generated-shoe-intact-right.png", "damaged": "generated-shoe-right.png"}


def _local_preview(request):
    return settings.DEBUG and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}


@never_cache
@require_safe
def preview(request):
    scenario = request.GET.get("scenario", "retake")
    if not _local_preview(request) or scenario not in SCENARIOS:
        return HttpResponseNotFound()
    return render(request, "inspections/index.html", preview_context(scenario))


@never_cache
@require_safe
def preview_progress(request):
    scenario = request.GET.get("scenario")
    step = request.GET.get("step", "")
    if not _local_preview(request) or scenario not in PLAYABLE:
        return HttpResponseNotFound()
    if len(step) != 1 or step not in "0123456789":
        return HttpResponseNotFound()
    context = preview_context(scenario, step=int(step))
    if context is None:
        return HttpResponseNotFound()
    return render(request, "inspections/index.html#snapshot", context)


@never_cache
@require_safe
def preview_photo(request, name):
    if not _local_preview(request) or name not in _PHOTOS:
        return HttpResponseNotFound()
    path = Path(__file__).with_name("testdata") / _PHOTOS[name]
    return FileResponse(path.open("rb"), content_type="image/png")
