import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.deals.models import Deal
from apps.evidence.forms import PrepareUploadForm
from apps.evidence.models import EvidencePhoto
from apps.evidence.permissions import (
    EvidenceNotFoundError, EvidencePermissionError, EvidenceStateError,
)
from apps.evidence.selectors import get_authorized_photo_url
from apps.evidence.services import finalize_upload, remove_presell_photo, request_upload
from apps.evidence.validation import MAX_FILE_BYTES, EvidenceValidationError
from integrations.storage import (
    EvidenceObjectNotFound, EvidenceObjectTooLarge, EvidenceStorageError,
    LocalEvidenceStorage, get_evidence_storage,
)


def _wants_json(request) -> bool:
    return (
        "application/json" in request.headers.get("Accept", "")
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or (request.content_type or "").startswith("application/json")
    )


def _parse_payload(request):
    if (request.content_type or "").startswith("application/json"):
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return body if isinstance(body, dict) else None
    return request.POST


def _first_form_error(form) -> tuple[str, str]:
    for errs in form.errors.as_data().values():
        if errs:
            return errs[0].message, errs[0].code or "invalid_input"
    return "Data unggahan tidak valid.", "invalid_input"


def _json_error(message: str, status: int, *, code: str | None = None) -> JsonResponse:
    payload = {"error": message}
    if code:
        payload["code"] = code
    return JsonResponse(payload, status=status)


def _require_local_storage() -> LocalEvidenceStorage:
    if not settings.DEBUG:
        raise Http404()
    storage = get_evidence_storage()
    if not isinstance(storage, LocalEvidenceStorage):
        raise Http404()
    return storage


@never_cache
@require_POST
def prepare_upload(request, deal_id):
    if not request.user.is_authenticated:
        return _json_error("Silakan masuk ke akunmu terlebih dahulu.", 401)
    deal = get_object_or_404(Deal, pk=deal_id)
    data = _parse_payload(request)
    if data is None:
        return _json_error("Format data permintaan tidak valid.", 400, code="invalid_json")
    form = PrepareUploadForm(data)
    if not form.is_valid():
        message, code = _first_form_error(form)
        return _json_error(message, 400, code=code)
    try:
        ticket = request_upload(deal=deal, actor=request.user, **form.cleaned_data)
    except EvidencePermissionError as exc:
        return _json_error(str(exc), 403)
    except EvidenceValidationError as exc:
        return _json_error(exc.message, 400, code=exc.code)
    except EvidenceStateError as exc:
        return _json_error(str(exc), 409)
    except EvidenceStorageError:
        return _json_error("Layanan penyimpanan sementara tidak tersedia. Coba lagi.", 503)

    return JsonResponse(
        {
            "upload_id": str(ticket.upload.id),
            "upload_url": ticket.presigned.url,
            "method": ticket.presigned.method,
            "headers": ticket.presigned.headers,
            "expires_at": ticket.presigned.expires_at.isoformat(),
            "finalize_url": reverse("evidence:finalize_upload", args=[deal.id, ticket.upload.id]),
        },
        status=201,
    )


@never_cache
@require_POST
def finalize_upload_view(request, deal_id, upload_id):
    if not request.user.is_authenticated:
        return _json_error("Silakan masuk ke akunmu terlebih dahulu.", 401)
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        photo = finalize_upload(deal=deal, upload_id=upload_id, actor=request.user)
    except EvidencePermissionError as exc:
        return _json_error(str(exc), 403)
    except EvidenceNotFoundError as exc:
        return _json_error(str(exc), 404)
    except EvidenceValidationError as exc:
        return _json_error(exc.message, 400, code=exc.code)
    except EvidenceStateError as exc:
        return _json_error(str(exc), 409)

    deal.refresh_from_db(fields=["status"])
    return JsonResponse(
        {
            "photo_id": str(photo.id),
            "stage": photo.stage,
            "kind": photo.kind,
            "angle": photo.angle,
            "width": photo.width,
            "height": photo.height,
            "revision_version": photo.revision.version,
            "deal_status": deal.status,
            "photo_url": reverse("evidence:photo_read", args=[deal.id, photo.id]),
        },
        status=200,
    )


@never_cache
@require_POST
def remove_presell_photo_view(request, deal_id, photo_id):
    if not request.user.is_authenticated:
        if _wants_json(request):
            return _json_error("Silakan masuk ke akunmu terlebih dahulu.", 401)
        return redirect(f"{reverse('accounts:login')}?next={reverse('deals:detail', args=[deal_id])}")

    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        revision = remove_presell_photo(deal=deal, photo_id=photo_id, actor=request.user)
    except EvidencePermissionError as exc:
        return _json_error(str(exc), 403) if _wants_json(request) else HttpResponseForbidden(str(exc))
    except EvidenceNotFoundError as exc:
        if _wants_json(request):
            return _json_error(str(exc), 404)
        raise Http404(str(exc)) from exc
    except EvidenceStateError as exc:
        if _wants_json(request):
            return _json_error(str(exc), 409)
        messages.error(request, str(exc))
        return redirect("deals:detail", deal_id=deal.id)

    deal.refresh_from_db(fields=["status"])
    if _wants_json(request):
        return JsonResponse({"revision_version": revision.version, "deal_status": deal.status}, status=200)
    messages.success(request, "Foto berhasil dihapus dari versi kondisi aktif.")
    return redirect("deals:detail", deal_id=deal.id)


@never_cache
@login_required
@require_GET
def photo_read(request, deal_id, photo_id):
    deal = get_object_or_404(Deal, pk=deal_id)
    try:
        presigned = get_authorized_photo_url(deal=deal, photo_id=photo_id, actor=request.user)
    except EvidencePermissionError as exc:
        return HttpResponseForbidden(str(exc))
    except EvidenceNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except EvidenceStorageError:
        return HttpResponse("Foto sementara tidak dapat diakses.", status=503)
    return HttpResponseRedirect(presigned.url)


@never_cache
@require_http_methods(["PUT"])
def local_upload(request, token):
    storage = _require_local_storage()
    if not request.user.is_authenticated:
        return _json_error("Silakan masuk ke akunmu terlebih dahulu.", 401)
    try:
        object_key = storage.verify_token(token, expected_action="PUT")
    except EvidenceStorageError as exc:
        return _json_error(str(exc), 403)
    try:
        storage.write_bytes(object_key, request.body, max_bytes=MAX_FILE_BYTES)
    except EvidenceObjectTooLarge:
        return _json_error("Ukuran foto melebihi batas maksimal 10 MB.", 413)
    except EvidenceStorageError:
        return _json_error("Objek unggahan sudah ada.", 409)
    return HttpResponse(status=204)


@never_cache
@require_GET
def local_read(request, token):
    storage = _require_local_storage()
    try:
        object_key = storage.verify_token(token, expected_action="GET")
    except EvidenceStorageError:
        return HttpResponseForbidden("Tautan foto tidak berlaku atau kedaluwarsa.")
    content_type = EvidencePhoto.objects.filter(object_key=object_key).values_list("content_type", flat=True).first()
    if not content_type:
        raise Http404()
    try:
        data = storage.read_bytes(object_key, max_bytes=MAX_FILE_BYTES)
    except EvidenceObjectNotFound as exc:
        raise Http404() from exc
    response = HttpResponse(data, content_type=content_type)
    response["X-Content-Type-Options"] = "nosniff"
    return response
