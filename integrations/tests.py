from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from integrations.storage import profile_storage_backend


class ProfileStorageBackendTests(SimpleTestCase):
    def test_empty_s3_settings_keep_local_file_storage(self):
        backend = profile_storage_backend(
            endpoint="",
            region="",
            access_key="",
            secret_key="",
            bucket="profile-photos",
        )

        self.assertEqual(
            backend,
            {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        )

    def test_complete_s3_settings_use_private_signed_storage(self):
        backend = profile_storage_backend(
            endpoint="https://project.storage.supabase.co/storage/v1/s3",
            region="ap-southeast-1",
            access_key="test-access-key",
            secret_key="test-secret-key",
            bucket="profile-photos",
        )

        self.assertEqual(backend["BACKEND"], "storages.backends.s3.S3Storage")
        self.assertEqual(backend["OPTIONS"]["bucket_name"], "profile-photos")
        self.assertTrue(backend["OPTIONS"]["querystring_auth"])
        self.assertEqual(backend["OPTIONS"]["querystring_expire"], 300)
        self.assertFalse(backend["OPTIONS"]["file_overwrite"])

    def test_partial_s3_settings_fail_fast(self):
        with self.assertRaises(ImproperlyConfigured):
            profile_storage_backend(
                endpoint="https://project.storage.supabase.co/storage/v1/s3",
                region="",
                access_key="test-access-key",
                secret_key="",
                bucket="profile-photos",
            )
