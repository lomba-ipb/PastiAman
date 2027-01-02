from datetime import datetime, timedelta, timezone as dt_timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from uuid import uuid4

from botocore.exceptions import ClientError
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from integrations.storage import (
    EvidenceObjectNotFound, EvidenceObjectTooLarge, EvidenceStorageError, LocalEvidenceStorage,
    S3EvidenceStorage, build_evidence_object_key, get_evidence_storage, profile_storage_backend,
    validate_evidence_object_key,
)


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


class EvidenceObjectKeyTests(SimpleTestCase):
    def test_builds_and_validates_unique_key_and_rejects_traversal(self):
        deal_id, upload_id = uuid4(), uuid4()
        key = build_evidence_object_key(deal_id=deal_id, stage="PRESELL", upload_id=upload_id)
        self.assertEqual(key, f"deals/{deal_id}/presell/{upload_id}")
        self.assertEqual(validate_evidence_object_key(key), key)

        with self.assertRaises(ValueError):
            build_evidence_object_key(deal_id=deal_id, stage="OTHER", upload_id=upload_id)
        for bad in (
            f"../deals/{deal_id}/presell/{upload_id}", f"deals/{deal_id}/presell/../{upload_id}",
            f"deals/not-a-uuid/presell/{upload_id}", f"deals/{deal_id}/other/{upload_id}",
            f"deals\\{deal_id}\\presell\\{upload_id}",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_evidence_object_key(bad)


class S3EvidenceStorageTests(SimpleTestCase):
    def setUp(self):
        self.key = build_evidence_object_key(deal_id=uuid4(), stage="PRESELL", upload_id=uuid4())
        self.now = datetime(2027, 1, 2, 12, 0, tzinfo=dt_timezone.utc)

    def _adapter(self, client):
        return S3EvidenceStorage(
            endpoint="https://s3.example.test", region="ap-southeast-1",
            access_key="ak", secret_key="sk", bucket="evidence", client=client,
        )

    def test_presigned_put_and_get_hide_secret_url_and_enforce_ttl(self):
        client = MagicMock()
        client.generate_presigned_url.side_effect = [
            "https://s3.example.test/evidence/put?X-Amz-Signature=secret-put",
            "https://s3.example.test/evidence/get?X-Amz-Signature=secret-get",
        ]
        adapter = self._adapter(client)
        put = adapter.create_upload_url(self.key, content_type="image/jpeg", expires_in=300, now=self.now)
        self.assertEqual((put.method, put.headers, put.expires_at), ("PUT", {"Content-Type": "image/jpeg"}, self.now + timedelta(seconds=300)))
        self.assertNotIn("secret-put", repr(put))
        client.generate_presigned_url.assert_any_call(
            "put_object", Params={"Bucket": "evidence", "Key": self.key, "ContentType": "image/jpeg"}, ExpiresIn=300, HttpMethod="PUT",
        )
        get = adapter.create_read_url(self.key, expires_in=60, now=self.now)
        self.assertEqual((get.method, get.expires_at), ("GET", self.now + timedelta(seconds=60)))
        self.assertNotIn("secret-get", repr(get))
        with self.assertRaises(ValueError):
            adapter.create_read_url(self.key, expires_in=301)

    def test_read_bytes_and_delete_handle_missing_oversize_and_errors(self):
        client = MagicMock()
        adapter = self._adapter(client)
        client.get_object.return_value = {"ContentLength": 5, "Body": BytesIO(b"hello")}
        self.assertEqual(adapter.read_bytes(self.key, max_bytes=10), b"hello")

        for response in ({"ContentLength": 20, "Body": BytesIO(b"x" * 20)}, {"Body": BytesIO(b"x" * 11)}):
            client.get_object.return_value = response
            with self.assertRaises(EvidenceObjectTooLarge):
                adapter.read_bytes(self.key, max_bytes=10)

        client.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey", "Message": "Missing"}}, "GetObject")
        with self.assertRaises(EvidenceObjectNotFound):
            adapter.read_bytes(self.key)
        client.get_object.side_effect = ClientError({"Error": {"Code": "AccessDenied", "Message": "Denied"}}, "GetObject")
        with self.assertRaises(EvidenceStorageError):
            adapter.read_bytes(self.key)

        adapter.delete_object(self.key)
        client.delete_object.assert_called_once_with(Bucket="evidence", Key=self.key)


class LocalAndFactoryEvidenceStorageTests(SimpleTestCase):
    def setUp(self):
        self.key = build_evidence_object_key(deal_id=uuid4(), stage="POSTSELL", upload_id=uuid4())
        self.now = datetime(2027, 1, 2, 12, 0, tzinfo=dt_timezone.utc)

    def test_local_tokens_enforce_action_expiry_and_no_overwrite(self):
        with TemporaryDirectory() as tmp:
            adapter = LocalEvidenceStorage(root=Path(tmp) / "private_evidence")
            put_tok = adapter.create_upload_url(self.key, expires_in=60, now=self.now).url.strip("/").split("/")[-1]
            get_tok = adapter.create_read_url(self.key, expires_in=60, now=self.now).url.strip("/").split("/")[-1]
            self.assertEqual(adapter.verify_token(put_tok, expected_action="PUT", now=self.now), self.key)
            self.assertEqual(adapter.verify_token(get_tok, expected_action="GET", now=self.now), self.key)
            for args in ((put_tok, "GET", self.now), (put_tok, "PUT", self.now + timedelta(seconds=61)), (put_tok + "x", "PUT", self.now)):
                with self.assertRaises(EvidenceStorageError):
                    adapter.verify_token(args[0], expected_action=args[1], now=args[2])

            adapter.write_bytes(self.key, b"img-bytes", max_bytes=32)
            self.assertEqual(adapter.read_bytes(self.key, max_bytes=32), b"img-bytes")
            with self.assertRaises(EvidenceStorageError):
                adapter.write_bytes(self.key, b"overwrite", max_bytes=32)
            with self.assertRaises(EvidenceObjectTooLarge):
                adapter.read_bytes(self.key, max_bytes=4)
            adapter.delete_object(self.key)
            adapter.delete_object(self.key)
            with self.assertRaises(EvidenceObjectNotFound):
                adapter.read_bytes(self.key)

    @override_settings(
        DEBUG=True, SUPABASE_S3_ENDPOINT_URL="", SUPABASE_S3_REGION="",
        SUPABASE_S3_ACCESS_KEY_ID="", SUPABASE_S3_SECRET_ACCESS_KEY="", SUPABASE_EVIDENCE_BUCKET="evidence",
    )
    def test_factory_rejects_local_when_not_debug_and_uses_path_style_s3(self):
        self.assertIsInstance(get_evidence_storage(), LocalEvidenceStorage)
        with override_settings(DEBUG=False), self.assertRaises(ImproperlyConfigured):
            get_evidence_storage()

        s3_settings = dict(
            DEBUG=False, SUPABASE_S3_ENDPOINT_URL="https://proj.storage.supabase.co/storage/v1/s3",
            SUPABASE_S3_REGION="ap-southeast-1", SUPABASE_S3_ACCESS_KEY_ID="ak",
            SUPABASE_S3_SECRET_ACCESS_KEY="sk", SUPABASE_EVIDENCE_BUCKET="evidence",
        )
        with override_settings(**s3_settings), patch("boto3.client") as mock_client:
            self.assertIsInstance(get_evidence_storage(), S3EvidenceStorage)
            cfg = mock_client.call_args.kwargs["config"]
            self.assertEqual((cfg.s3["addressing_style"], cfg.request_checksum_calculation), ("path", "when_required"))
        with override_settings(**(s3_settings | {"SUPABASE_S3_SECRET_ACCESS_KEY": ""})), self.assertRaises(ImproperlyConfigured):
            get_evidence_storage()
