from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponseNotFound
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .preview import PLAYABLE, SCENARIOS, preview_context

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
