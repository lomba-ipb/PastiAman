from dataclasses import replace
from datetime import timedelta
from types import ModuleType
from unittest.mock import Mock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.test import Client
from django.urls import Resolver404, path, resolve

from integrations.gemini import GeminiUnavailable

from . import persistence, services, views
from .test_agent import ANGLES, SCRATCH, guided, view
from .test_persistence import InspectionDatabaseCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE
from .test_summary import checkpoint


class ExecutionEndpointCase(InspectionDatabaseCase):
    def setUp(self):
        super().setUp()
        self.seller, self.buyer, self.outsider, self.other_seller = (
            get_user_model().objects.create_user(username=name)
            for name in ("seller", "buyer", "outsider", "other-seller")
        )
        self.run = self.Run.objects.create(**persistence.run_fields(self.initial))
        other = self.initial.model_copy(update={"deal_id": "other", "revision_id": "r2"})
        self.other = self.Run.objects.create(**persistence.run_fields(other))
        self.access = views.PresellExecutionAccess(self.run.pk, "deal", "r1", self.initial.photos)
        self.eligible = True
        self.authorize = Mock(side_effect=self.permission)
        self.reader = Mock(side_effect=lambda scope: self.Run.objects.get(pk=scope.run_id))
        self.storage = Mock(return_value=DAMAGED_SHOE.read_bytes())
        self.inspect = self.enterContext(patch("apps.inspections.tools.inspect_photo_view"))
        self.inspect.return_value = view("right", defects=[SCRATCH])
        self.url = f"/inspeksi/{self.run.pk}/lanjut/"
        routes = ModuleType("test_execution_urls")
        routes.urlpatterns = [
            path("csrf/", lambda request: HttpResponse(get_token(request))),
            path("inspeksi/<uuid:run_id>/lanjut/", views.advance_presell, {
                "authorize_execution": self.authorize, "load_run": self.reader,
                "load_original": self.storage, "clock": lambda: self.now,
            }, name="advance-presell"),
        ]
        self.routes = routes
        self.enterContext(self.settings(ROOT_URLCONF=routes))
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.seller)
        self.execution_token = views.presell_execution_token(self.seller, self.run.pk, self.initial)

    def permission(self, user, run_id):
        if user == self.seller and run_id == self.run.pk and self.eligible:
            return self.access

    def post(self, expected_status, url=None, **data):
        data.setdefault("execution_token", self.execution_token)
        token = self.client.get("/csrf/").content.decode()
        response = self.client.post(url or self.url, data, HTTP_X_CSRFTOKEN=token)
        self.assertEqual((response.status_code, response.content), (expected_status, b""))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("Location", response)

    def assert_no_work(self):
        self.storage.assert_not_called()
        self.inspect.assert_not_called()
        self.assertFalse(self.Step.objects.exists())
        self.assertFalse(self.Run.objects.filter(lease_token__isnull=False).exists())


class ExecutionAccessTests(ExecutionEndpointCase):
    def test_only_post_with_csrf_and_no_production_route(self):
        with self.settings(ROOT_URLCONF="config.urls"), self.assertRaises(Resolver404):
            resolve(self.url)
        for method in (self.client.get, self.client.head):
            self.assertEqual(method(self.url).status_code, 405)
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.client.get("/csrf/")
        self.assertEqual(self.client.post(self.url, HTTP_X_CSRFTOKEN="invalid").status_code, 403)
        self.authorize.assert_not_called()
        self.assert_no_work()

    def test_seller_can_only_execute_one_server_selected_photo(self):
        before = checkpoint([guided("sole"), guided("right")])
        self.access = replace(self.access, photos=before.photos)
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(before))
        self.execution_token = views.presell_execution_token(self.seller, self.run.pk, before)
        self.post(204, self.url + "?angle=sole", evidence_id="photo-sole", deal_id="other",
                  revision_id="r2", lease_token=str(uuid4()), status="FAILED", step="99")
        self.storage.assert_called_once_with(self.access, "photo-right")
        self.inspect.assert_called_once_with("shoes", "right", DAMAGED_SHOE.read_bytes())
        done = self.reload(self.run, before)
        self.assertEqual(list(done.results), ["photo-right"])
        self.assertEqual(done.results["photo-right"].defects, [SCRATCH])
        step = self.Step.objects.get()
        self.assertEqual((step.run_id, step.sequence, step.outcome), (self.run.pk, 1, "SUCCEEDED"))
        self.assertIsNone(step.run.lease_token)

    def test_denied_actors_deals_and_states_cannot_read_runs(self):
        self.client.logout()
        self.post(404)
        self.authorize.assert_not_called()
        for actor in (self.buyer, self.outsider, self.other_seller):
            self.client.force_login(actor)
            self.post(404, role="seller", user_id=self.seller.pk)
        self.client.force_login(self.seller)
        for key in (self.other.pk, uuid4()):
            self.post(404, f"/inspeksi/{key}/lanjut/")
        self.eligible = False
        self.post(404)
        self.reader.assert_not_called()
        self.assert_no_work()

    def test_read_access_and_mismatched_scopes_fail_closed(self):
        read = views.PresellAccess(self.run.pk, "deal", "r1", self.initial.photos, "Sepatu", None)
        self.authorize.side_effect = [read, replace(self.access, run_id=self.other.pk)]
        self.post(404)
        self.post(404)
        self.reader.assert_not_called()
        for change in ({"deal_id": "other"}, {"revision_id": "r2"}, {"photos": (guided("sole"),)}):
            self.authorize.side_effect = [replace(self.access, **change)]
            self.post(404)
        self.authorize.side_effect = self.permission
        self.reader.side_effect = [self.other, self.Run.DoesNotExist()]
        self.post(404)
        self.post(404)
        self.assert_no_work()

    def test_revocation_or_changed_revision_before_download_releases_lease(self):
        for revoked in (None, KeyError(), PermissionDenied(), replace(self.access, revision_id="r2")):
            self.authorize.side_effect = [self.access, revoked]
            self.post(404)
            self.assert_no_work()

    def test_only_storage_outage_records_evidence_failure(self):
        self.authorize.side_effect = [self.access, OSError("private")]
        self.post(503)
        self.assert_no_work()
        self.authorize.side_effect = self.permission
        self.storage.side_effect = OSError("private")
        self.post(204)
        self.assertEqual(self.Step.objects.get().error_code, "EVIDENCE_UNAVAILABLE")
        self.inspect.assert_not_called()

    def test_busy_and_ready_runs_do_not_execute(self):
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        self.post(204)
        self.assertTrue(services.release_presell_lease(self.run, token, now=self.now))
        ready = checkpoint(map(guided, ANGLES), {f"photo-{a}": view(a) for a in ANGLES})
        self.access = replace(self.access, photos=ready.photos)
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(ready))
        self.execution_token = views.presell_execution_token(self.seller, self.run.pk, ready)
        self.post(204)
        self.assert_no_work()

    def test_provider_outage_waits_for_retry_then_recovers(self):
        self.storage.return_value = INTACT_SHOE.read_bytes()
        self.inspect.side_effect = [GeminiUnavailable("private", 90), view("right")]
        self.post(204)
        pending = self.reload(self.run, self.initial)
        self.execution_token = views.presell_execution_token(self.seller, self.run.pk, pending)
        self.assertEqual(pending.retry.retry_at, self.now + timedelta(seconds=90))
        self.now += timedelta(seconds=89)
        self.post(204)
        self.storage.assert_called_once_with(self.access, "photo-right")
        self.now += timedelta(seconds=1)
        self.post(204)
        done = self.reload(self.run, self.initial)
        self.assertIsNone(done.retry)
        self.assertEqual([s.outcome for s in done.steps], ["FAILED", "SUCCEEDED"])

    def test_stale_snapshot_cannot_repeat_an_attempt(self):
        self.reader.side_effect = [self.run, self.run]
        self.post(204)
        self.post(409)
        self.assertEqual(self.Step.objects.count(), 1)
        self.assertEqual(self.inspect.call_count, 1)

    def test_expired_lease_discards_late_result(self):
        def slow(*args):
            self.now += timedelta(seconds=60)
            return view("right")

        self.inspect.side_effect = slow
        self.post(409)
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())

    def test_database_outage_returns_empty_unavailable_response(self):
        self.reader.side_effect = OperationalError("private")
        self.post(503)
        self.assert_no_work()
