import httpx
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from integrations.splat3d import SplatError, download_scene, get_scene, start_scene

ERRORS = (SplatError, httpx.HTTPError, KeyError)


@login_required
@require_POST
def upload_video(request):
    video = request.FILES.get("video")
    try:
        if not video or not video.content_type.startswith("video/") or video.size > 500 * 1024 * 1024:
            raise SplatError("Pilih video, maksimal 500 MB.")
        request.session["scene_id"] = start_scene(video, video.size, video.content_type)
    except ERRORS as error:
        messages.error(request, str(error))
    return redirect("demo")


@login_required
def video_status(request):
    try:
        return JsonResponse(get_scene(request.session["scene_id"]))
    except ERRORS as error:
        return JsonResponse({"error": str(error)}, status=502)


@login_required
def video_file(request):
    try:
        content, kind = download_scene(request.session["scene_id"])
    except ERRORS:
        return HttpResponse("Unduhan gagal.", status=502)
    return HttpResponse(content, content_type="application/octet-stream", headers={"X-Splat-Format": kind})