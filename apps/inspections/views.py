import json
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.signing import Signer
from django.db import OperationalError
from django.http import FileResponse, HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_safe

from integrations.storage import PHOTO_TTL, SignedPhoto

from . import agent, persistence, services
from .presentation import persisted_snapshot
from .preview import PLAYABLE, SCENARIOS, preview_context
from .schemas import InspectionPhoto, PresellProgress


@dataclass(frozen=True)
class PresellAccess:
    run_id: UUID
    deal_id: str
    revision_id: str
    photos: tuple[InspectionPhoto, ...]
    product_name: str
    cover_id: str | None


@dataclass(frozen=True)
class PresellExecutionAccess:
    run_id: UUID
    deal_id: str
    revision_id: str
    photos: tuple[InspectionPhoto, ...]


def presell_execution_token(user, run_id: UUID, progress: PresellProgress) -> str:
    """Sign one authorized checkpoint without exposing its contents to the browser."""
    snapshot = progress.model_dump(mode="json")
    # Set iteration and JSON object order can vary between workers.
    snapshot["retired_ids"] = sorted(progress.retired_ids)
    payload = json.dumps([str(user.pk), str(run_id), snapshot], sort_keys=True)
    return Signer(salt="inspections.presell.execute.v1", algorithm="sha256").signature(payload)


class _AuthorizationUnavailable(Exception):
    """Keep permission lookup failures out of the agent's storage retry policy."""


@never_cache
@require_POST
def advance_presell(request, run_id, *, authorize_execution, load_run, load_original, clock=timezone.now):
    """Advance one authorized presell attempt using only server-selected evidence."""
    if not request.user.is_authenticated:
        return HttpResponseNotFound()

    def current_access():
        try:
            return authorize_execution(request.user, run_id)
        except (KeyError, PermissionError):
            raise PermissionDenied from None
        except OSError as error:
            raise _AuthorizationUnavailable from error

    def load_image(evidence_id):
        if current_access() != access:
            raise PermissionDenied
        return load_original(access, evidence_id)

    try:
        access = current_access()
        if not isinstance(access, PresellExecutionAccess) or access.run_id != run_id:
            return HttpResponseNotFound()
        run = load_run(access)
        if run is None:
            return HttpResponseNotFound()
        progress = persistence.restore_run(
            vars(run), run_id=run_id, deal_id=access.deal_id,
            revision_id=access.revision_id, photos=access.photos,
        )
        tokens = request.POST.getlist("execution_token")
        if (
            len(tokens) != 1 or "execution_token" in request.FILES
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", tokens[0])
        ):
            return HttpResponse(status=400)
        if not constant_time_compare(tokens[0], presell_execution_token(request.user, run_id, progress)):
            return HttpResponse(status=409)
        services.execute_presell_attempt(run, progress, load_image, clock=clock)
    except services.PresellConflict:
        return HttpResponse(status=409)
    except (ObjectDoesNotExist, PermissionDenied, PermissionError, ValueError):
        return HttpResponseNotFound()
    except (OperationalError, OSError, _AuthorizationUnavailable):
        return HttpResponse(status=503)
    return HttpResponse(status=204)


_ACTIVE_STATUSES = {"PENDING", "IN_PROGRESS", "RETRY_PENDING"}


def _saved_context(request, run_id, authorize, load_rows, *, include_cover=False,
                   authorize_execution=None, clock=timezone.now):
    if not request.user.is_authenticated:
        return None
    try:
        access = authorize(request.user, run_id)
        if access is None or access.run_id != run_id:
            return None
        row, steps = load_rows(access)
        covers = {}
        if include_cover and access.cover_id:
            covers[access.cover_id] = reverse("saved-photo", args=[run_id])
        progress, context = persisted_snapshot(
            row, steps, run_id=run_id, deal_id=access.deal_id, revision_id=access.revision_id,
            photos=access.photos, product_name=access.product_name, photo_urls=covers,
        )
    except (ObjectDoesNotExist, PermissionDenied, ValueError):
        return None
    if (authorize_execution is not None and "lease_expires_at" in row
            and context["timeline"]["status"] in _ACTIVE_STATUSES):
        context.update(_execution_control(
            request.user, access, progress, row["lease_expires_at"], authorize_execution, clock(),
        ))
    return access, context


@never_cache
@require_GET
def saved_photo(request, run_id, *, authorize, load_rows, sign, clock=timezone.now):
    saved = _saved_context(request, run_id, authorize, load_rows)
    if not saved:
        return HttpResponseNotFound()
    access, _ = saved
    if not any(p.kind == "GUIDED" and p.evidence_id == access.cover_id for p in access.photos):
        return HttpResponseNotFound()
    try:
        link = sign(access, expires_in=PHOTO_TTL)
        if not isinstance(link, SignedPhoto) or not link.valid_for(run_id, access.cover_id, clock()):
            return HttpResponse(status=503)
        return HttpResponseRedirect(link.url, headers={"Referrer-Policy": "no-referrer"})
    except (PermissionDenied, PermissionError, FileNotFoundError, ObjectDoesNotExist):
        return HttpResponseNotFound()
    except (OSError, ValueError):
        return HttpResponse(status=503)


def _execution_control(user, access, progress, lease_expiry, authorize_execution, now):
    try:
        grant = authorize_execution(user, access.run_id)
    except (ObjectDoesNotExist, PermissionDenied, KeyError, ValueError, OSError, OperationalError):
        return {}
    if grant != PresellExecutionAccess(access.run_id, access.deal_id, access.revision_id, access.photos):
        return {}
    if (lease_expiry and lease_expiry > now) or not agent.can_resume_presell_inspection(progress, now):
        return {"execution_state": "WAIT"}
    return {
        "execution_state": "READY",
        "execution_url": reverse("advance-presell", args=[access.run_id]),
        "execution_token": presell_execution_token(user, access.run_id, progress),
    }


@never_cache
@require_safe
def saved_result(request, run_id, *, authorize, load_rows, fragment=False,
                 authorize_execution=None, clock=timezone.now):
    saved = _saved_context(
        request, run_id, authorize, load_rows, include_cover=not fragment,
        authorize_execution=authorize_execution, clock=clock,
    )
    if not saved:
        return HttpResponseNotFound()
    _, context = saved
    context["saved"] = True
    if context["timeline"]["status"] in _ACTIVE_STATUSES:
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
