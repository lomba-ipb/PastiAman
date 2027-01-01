import os

import httpx

BASE = "https://api.splat-3d.com/v1/scenes"


class SplatError(Exception):
    pass


def _request(method, path="", timeout=30, **kwargs):
    if not (key := os.environ.get("SPLAT3D_API_KEY")):
        raise SplatError("SPLAT3D_API_KEY belum diatur di terminal server.")
    response = httpx.request(method, BASE + path, headers={"Authorization": f"Bearer {key}"},
                             timeout=timeout, **kwargs)
    if response.is_error:
        raise SplatError(f"Splat3D {response.status_code}: {response.text[:200]}")
    return response


def start_scene(file, size, content_type):
    scene = _request("POST", json={"content_type": content_type, "file_size": size, "preset": "fast"}).json()["data"]
    upload = httpx.put(scene["upload_url"], content=file.chunks(1024 * 1024), timeout=600,
                       headers={"Content-Type": content_type, "Content-Length": str(size)})
    if upload.is_error:
        raise SplatError("Upload video gagal.")
    _request("POST", f"/{scene['scene_id']}/process")
    return scene["scene_id"]


def get_scene(scene_id):
    return _request("GET", f"/{scene_id}").json()["data"]


def download_scene(scene_id):
    response = _request("GET", f"/{scene_id}/download", 300, params={"format": "spz"}, follow_redirects=True)
    return response.content, response.headers.get("X-Splat-Format", "spz")