"""Storage configuration for private user-uploaded files."""

from django.core.exceptions import ImproperlyConfigured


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
