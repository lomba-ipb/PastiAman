"""Storage configuration and private evidence storage adapters."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core import signing
from django.core.exceptions import ImproperlyConfigured

DEFAULT_UPLOAD_TTL_SECONDS = 300
DEFAULT_READ_TTL_SECONDS = 120
MAX_PRESIGNED_TTL_SECONDS = 300
MAX_EVIDENCE_READ_BYTES = 10 * 1024 * 1024

_VALID_STAGES = frozenset({"presell", "postsell"})
_NOT_FOUND_S3_CODES = frozenset({"NoSuchKey", "404", "NotFound"})
_LOCAL_TOKEN_SALT = "integrations.storage.local_evidence"


class EvidenceStorageError(Exception):
    """Base error for private evidence storage operations."""


class EvidenceObjectNotFound(EvidenceStorageError):
    """Raised when a requested evidence object does not exist in storage."""


class EvidenceObjectTooLarge(EvidenceStorageError):
    """Raised when an evidence object exceeds the allowed byte limit."""


@dataclass(frozen=True)
class PresignedUrl:
    """Short-lived signed upload or read URL; omits the secret URL from repr."""

    url: str = field(repr=False)
    method: str
    object_key: str
    expires_at: datetime
    headers: dict[str, str] = field(default_factory=dict)


def _normalize_uuid(value: UUID | str, label: str) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"Invalid {label} UUID.") from exc


def build_evidence_object_key(*, deal_id: UUID | str, stage: str, upload_id: UUID | str) -> str:
    """Build a unique, non-overwriting private storage key for one upload."""
    if not isinstance(stage, str) or stage.lower() not in _VALID_STAGES:
        raise ValueError("Invalid evidence stage.")
    return f"deals/{_normalize_uuid(deal_id, 'deal_id')}/{stage.lower()}/{_normalize_uuid(upload_id, 'upload_id')}"


def validate_evidence_object_key(object_key: str) -> str:
    """Ensure an evidence object key matches deals/<uuid>/<stage>/<uuid>."""
    if not isinstance(object_key, str) or "\\" in object_key:
        raise ValueError("Invalid evidence object key.")
    parts = object_key.split("/")
    if len(parts) != 4 or parts[0] != "deals" or parts[2] not in _VALID_STAGES:
        raise ValueError("Invalid evidence object key.")
    if object_key != build_evidence_object_key(deal_id=parts[1], stage=parts[2], upload_id=parts[3]):
        raise ValueError("Invalid evidence object key.")
    return object_key


def _utc_now(now: datetime | None = None) -> datetime:
    return now.astimezone(dt_timezone.utc) if now is not None else datetime.now(dt_timezone.utc)


def _prepare_presign(object_key: str, expires_in: int, now: datetime | None) -> tuple[str, int, datetime]:
    key = validate_evidence_object_key(object_key)
    if isinstance(expires_in, bool) or not isinstance(expires_in, int) or not (1 <= expires_in <= MAX_PRESIGNED_TTL_SECONDS):
        raise ValueError(f"expires_in must be between 1 and {MAX_PRESIGNED_TTL_SECONDS} seconds.")
    return key, expires_in, _utc_now(now) + timedelta(seconds=expires_in)


def _bounded_read(handle, max_bytes: int) -> bytes:
    payload = handle.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise EvidenceObjectTooLarge("Evidence object exceeds maximum allowed size.")
    return payload


def profile_storage_backend(*, endpoint, region, access_key, secret_key, bucket):
    credentials = (endpoint, region, access_key, secret_key)
    if not any(credentials):
        return {"BACKEND": "django.core.files.storage.FileSystemStorage"}
    if not all(credentials) or not bucket:
        raise ImproperlyConfigured(
            "Set all SUPABASE_S3_* values and SUPABASE_PROFILE_BUCKET, or leave "
            "the S3 values empty to use local file storage."
        )

    return {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "access_key": access_key,
            "secret_key": secret_key,
            "bucket_name": bucket,
            "endpoint_url": endpoint,
            "region_name": region,
            "addressing_style": "path",
            "querystring_auth": True,
            "querystring_expire": 300,
            "file_overwrite": False,
            "default_acl": None,
        },
    }


class S3EvidenceStorage:
    """Private S3-compatible storage adapter using SigV4 presigned PUT/GET URLs."""

    def __init__(self, *, endpoint: str, region: str, access_key: str, secret_key: str, bucket: str, client=None):
        self.bucket = bucket
        self._client = client if client is not None else self._build_client(endpoint, region, access_key, secret_key)

    @staticmethod
    def _build_client(endpoint: str, region: str, access_key: str, secret_key: str):
        import boto3
        from botocore.config import Config

        return boto3.client(
            "s3", endpoint_url=endpoint, region_name=region,
            aws_access_key_id=access_key, aws_secret_access_key=secret_key,
            config=Config(
                signature_version="s3v4", s3={"addressing_style": "path"},
                request_checksum_calculation="when_required", response_checksum_validation="when_required",
            ),
        )

    def create_upload_url(self, object_key: str, *, content_type: str | None = None,
                          expires_in: int = DEFAULT_UPLOAD_TTL_SECONDS, now: datetime | None = None) -> PresignedUrl:
        key, ttl, expires_at = _prepare_presign(object_key, expires_in, now)
        params = {"Bucket": self.bucket, "Key": key}
        headers = {"Content-Type": content_type} if content_type else {}
        if content_type:
            params["ContentType"] = content_type
        url = self._client.generate_presigned_url("put_object", Params=params, ExpiresIn=ttl, HttpMethod="PUT")
        return PresignedUrl(url=url, method="PUT", object_key=key, expires_at=expires_at, headers=headers)

    def create_read_url(self, object_key: str, *, expires_in: int = DEFAULT_READ_TTL_SECONDS,
                        now: datetime | None = None) -> PresignedUrl:
        key, ttl, expires_at = _prepare_presign(object_key, expires_in, now)
        url = self._client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=ttl, HttpMethod="GET",
        )
        return PresignedUrl(url=url, method="GET", object_key=key, expires_at=expires_at)

    def read_bytes(self, object_key: str, *, max_bytes: int = MAX_EVIDENCE_READ_BYTES) -> bytes:
        from botocore.exceptions import BotoCoreError, ClientError

        key = validate_evidence_object_key(object_key)
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) in _NOT_FOUND_S3_CODES:
                raise EvidenceObjectNotFound("Evidence object not found.") from exc
            raise EvidenceStorageError("Failed to read evidence object from S3.") from exc
        except BotoCoreError as exc:
            raise EvidenceStorageError("Failed to read evidence object from S3.") from exc

        body = response["Body"]
        try:
            if isinstance(response.get("ContentLength"), int) and response["ContentLength"] > max_bytes:
                raise EvidenceObjectTooLarge("Evidence object exceeds maximum allowed size.")
            return _bounded_read(body, max_bytes)
        except EvidenceObjectTooLarge:
            raise
        except (ClientError, BotoCoreError, OSError) as exc:
            raise EvidenceStorageError("Failed to read evidence stream from S3.") from exc
        finally:
            body.close()

    def delete_object(self, object_key: str) -> None:
        from botocore.exceptions import BotoCoreError, ClientError

        key = validate_evidence_object_key(object_key)
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except (ClientError, BotoCoreError) as exc:
            raise EvidenceStorageError("Failed to delete evidence object from S3.") from exc


class LocalEvidenceStorage:
    """DEBUG-only private filesystem storage using HMAC-signed upload/read tokens."""

    def __init__(self, *, root: Path | str, upload_url_prefix: str = "/bukti/local/upload/",
                 read_url_prefix: str = "/bukti/local/read/"):
        self.root = Path(root).resolve()
        self.upload_url_prefix = upload_url_prefix.rstrip("/") + "/"
        self.read_url_prefix = read_url_prefix.rstrip("/") + "/"

    def _path_for(self, object_key: str) -> Path:
        target = (self.root / validate_evidence_object_key(object_key)).resolve()
        target.relative_to(self.root)
        return target

    def _sign_token(self, action: str, object_key: str, expires_at: datetime) -> str:
        return signing.dumps({"a": action, "k": object_key, "exp": expires_at.timestamp()}, salt=_LOCAL_TOKEN_SALT)

    def verify_token(self, token: str, *, expected_action: str, now: datetime | None = None) -> str:
        try:
            payload = signing.loads(token, salt=_LOCAL_TOKEN_SALT)
        except signing.BadSignature as exc:
            raise EvidenceStorageError("Invalid local evidence token.") from exc
        exp = payload.get("exp") if isinstance(payload, dict) else None
        if not isinstance(payload, dict) or payload.get("a") != expected_action or not isinstance(exp, (int, float)):
            raise EvidenceStorageError("Invalid local evidence token.")
        if _utc_now(now).timestamp() > exp:
            raise EvidenceStorageError("Local evidence token has expired.")
        try:
            return validate_evidence_object_key(payload.get("k", ""))
        except ValueError as exc:
            raise EvidenceStorageError("Invalid object key in token.") from exc

    def create_upload_url(self, object_key: str, *, content_type: str | None = None,
                          expires_in: int = DEFAULT_UPLOAD_TTL_SECONDS, now: datetime | None = None) -> PresignedUrl:
        key, _, expires_at = _prepare_presign(object_key, expires_in, now)
        headers = {"Content-Type": content_type} if content_type else {}
        return PresignedUrl(
            url=f"{self.upload_url_prefix}{self._sign_token('PUT', key, expires_at)}/",
            method="PUT", object_key=key, expires_at=expires_at, headers=headers,
        )

    def create_read_url(self, object_key: str, *, expires_in: int = DEFAULT_READ_TTL_SECONDS,
                        now: datetime | None = None) -> PresignedUrl:
        key, _, expires_at = _prepare_presign(object_key, expires_in, now)
        return PresignedUrl(
            url=f"{self.read_url_prefix}{self._sign_token('GET', key, expires_at)}/",
            method="GET", object_key=key, expires_at=expires_at,
        )

    def write_bytes(self, object_key: str, data: bytes, *, max_bytes: int = MAX_EVIDENCE_READ_BYTES) -> None:
        if len(data) > max_bytes:
            raise EvidenceObjectTooLarge("Evidence object exceeds maximum allowed size.")
        target = self._path_for(object_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as handle:
                handle.write(data)
        except FileExistsError as exc:
            raise EvidenceStorageError("Evidence object already exists.") from exc

    def read_bytes(self, object_key: str, *, max_bytes: int = MAX_EVIDENCE_READ_BYTES) -> bytes:
        target = self._path_for(object_key)
        if not target.is_file():
            raise EvidenceObjectNotFound("Evidence object not found.")
        if target.stat().st_size > max_bytes:
            raise EvidenceObjectTooLarge("Evidence object exceeds maximum allowed size.")
        with target.open("rb") as handle:
            return _bounded_read(handle, max_bytes)

    def delete_object(self, object_key: str) -> None:
        try:
            self._path_for(object_key).unlink()
        except FileNotFoundError:
            pass


def get_evidence_storage() -> S3EvidenceStorage | LocalEvidenceStorage:
    """Return private S3 evidence storage, or DEBUG-only local storage when S3 is unconfigured."""
    endpoint = settings.SUPABASE_S3_ENDPOINT_URL
    region = settings.SUPABASE_S3_REGION
    access_key = settings.SUPABASE_S3_ACCESS_KEY_ID
    secret_key = settings.SUPABASE_S3_SECRET_ACCESS_KEY
    bucket = settings.SUPABASE_EVIDENCE_BUCKET
    credentials = (endpoint, region, access_key, secret_key)

    if any(credentials):
        if not all(credentials) or not bucket:
            raise ImproperlyConfigured(
                "Set all SUPABASE_S3_* values and SUPABASE_EVIDENCE_BUCKET for private evidence storage."
            )
        return S3EvidenceStorage(
            endpoint=endpoint, region=region, access_key=access_key, secret_key=secret_key, bucket=bucket,
        )
    if not settings.DEBUG:
        raise ImproperlyConfigured(
            "Configure SUPABASE_S3_* credentials for private evidence storage when DEBUG is False."
        )
    return LocalEvidenceStorage(root=Path(settings.MEDIA_ROOT) / "private_evidence")
