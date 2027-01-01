import re
from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock

from django.core.exceptions import PermissionDenied
from django.urls import include, path

from integrations.gemini import GeminiConfigurationError, GeminiUnavailable

from . import persistence, services, views
from .test_agent import ANGLES, SCRATCH, guided, view
from .test_execution_access import ExecutionEndpointCase
from .test_summary import checkpoint


class ExecutionControlCase(ExecutionEndpointCase):
    def setUp(self):
        super().setUp()
        self.page = f"/inspeksi/{self.run.pk}/"
        self.progress = self.page + "progres/"
        self.sign = Mock(side_effect=AssertionError("Unexpected cover signing"))
        read = {"authorize": self.read_access, "load_rows": self.rows}
        controls = read | {"authorize_execution": self.authorize, "clock": lambda: self.now}
        self.routes.urlpatterns += [
            path("inspeksi/<uuid:run_id>/", views.saved_result, controls),
            path("inspeksi/<uuid:run_id>/progres/", views.saved_result,
                 controls | {"fragment": True}, name="saved-progress"),
            path("inspeksi/<uuid:run_id>/foto/", views.saved_photo, read | {"sign": self.sign}, name="saved-photo"),
            path("", include("config.urls")),
        ]

    def read_access(self, user, run_id):
        if user in (self.seller, self.buyer) and run_id == self.run.pk:
            return views.PresellAccess(run_id, "deal", "r1", self.access.photos, "Sepatu kanvas", "photo-right")

    def rows(self, access):
        return self.Run.objects.values().get(pk=access.run_id), self.Step.objects.filter(run_id=access.run_id).values()

    def set_views(self, angles):
        before = checkpoint(map(guided, angles))
        self.access = replace(self.access, photos=before.photos)
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(before))


class ExecutionControlTests(ExecutionControlCase):
    def form(self, response, label):
        self.assertContains(response, 'data-execution="READY"', count=1)
        self.assertContains(response, label)
        self.assertContains(response, f'hx-post="{self.url}"', count=1)
        self.assertContains(response, 'id="advance" type="submit"', count=1)
        self.assertNotRegex(response.content.decode(), r'<form[^>]*hx-trigger')
        self.assertNotContains(response, "photo-right")
        fields = dict(re.findall(r'name="(csrfmiddlewaretoken|execution_token)" value="([^"]+)"',
                                 response.content.decode()))
        self.assertEqual(set(fields), {"csrfmiddlewaretoken", "execution_token"})
        return fields

    def assert_read_only(self, response, state="STOP"):
        self.assertContains(response, f'data-execution="{state}"', count=1)
        for value in ("hx-post", "execution_token", self.url):
            self.assertNotContains(response, value)

    def test_manual_posts_refresh_coverage_history_and_token_one_photo_at_a_time(self):
        self.set_views(["right", "sole"])
        self.inspect.side_effect = [view("right", defects=[SCRATCH]), view("sole")]
        page = self.client.get(self.page)
        first = self.form(page, "Mulai pemeriksaan")
        self.assertNotContains(page, "Tunggu hingga semua foto selesai diperiksa.")
        self.assert_no_work()
        self.assertEqual(self.client.post(self.url, first).status_code, 204)
        fragment = self.client.get(self.progress, HTTP_HX_REQUEST="true")
        second = self.form(fragment, "Lanjutkan pemeriksaan")
        self.assertNotEqual(first["execution_token"], second["execution_token"])
        for text in ("1 dari 6 sesuai", "1 temuan", "Kemungkinan goresan."):
            self.assertContains(fragment, text)
        self.assertNotContains(fragment, self.page + "foto/")
        self.assertEqual(self.client.post(self.url, first).status_code, 409)
        self.assertEqual(self.inspect.call_count, 1)
        self.assertEqual(self.client.post(self.url, second).status_code, 204)
        final = self.client.get(self.progress)
        self.assert_read_only(final)
        self.assertContains(final, 'data-action="NEEDS_EVIDENCE"')
        self.assertNotContains(final, "hx-get")
        self.assertContains(final, "data-kind=", count=2)
        self.assertEqual(self.Step.objects.count(), 2)

    def test_buyer_and_mismatched_or_revoked_execution_access_keep_read_only_polling(self):
        self.client.force_login(self.buyer)
        for url in (self.page, self.progress):
            response = self.client.get(url)
            self.assert_read_only(response)
            self.assertContains(response, self.progress)
        self.client.force_login(self.seller)
        self.form(self.client.get(self.page), "Mulai pemeriksaan")
        for grant in (None, PermissionDenied(), OSError(), replace(self.access, run_id=self.other.pk),
                      replace(self.access, deal_id="other"),
                      replace(self.access, revision_id="r2"), replace(self.access, photos=())):
            self.authorize.side_effect = [grant]
            self.assert_read_only(self.client.get(self.progress))
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assert_no_work()

    def test_revoked_seller_cannot_submit_a_previously_rendered_form(self):
        fields = self.form(self.client.get(self.page), "Mulai pemeriksaan")
        self.eligible = False
        self.assertEqual(self.client.post(self.url, fields).status_code, 404)
        self.assert_read_only(self.client.get(self.progress))
        self.assert_no_work()

    def test_lease_hides_controls_until_expiry_without_exposing_owner(self):
        token = services.acquire_presell_lease(self.run, self.initial, now=self.now)
        page = self.client.get(self.page)
        self.assert_read_only(page, "WAIT")
        self.assertNotContains(page, str(token))
        self.assertContains(page, self.progress)
        self.now += timedelta(seconds=60)
        self.form(self.client.get(self.progress), "Mulai pemeriksaan")
        self.assertFalse(self.Step.objects.exists())

    def test_wait_is_only_for_the_current_seller(self):
        services.acquire_presell_lease(self.run, self.initial, now=self.now)
        self.assert_read_only(self.client.get(self.progress), "WAIT")
        self.eligible = False
        self.assert_read_only(self.client.get(self.progress))
        self.client.force_login(self.buyer)
        self.assert_read_only(self.client.get(self.progress))
        self.inspect.assert_not_called()
        self.storage.assert_not_called()

    def test_retry_button_only_at_deadline_then_stop_on_failure(self):
        self.inspect.side_effect = [GeminiUnavailable("offline", 90), GeminiConfigurationError("private")]
        self.post(204)
        self.now += timedelta(seconds=89)
        waiting = self.client.get(self.progress)
        self.assert_read_only(waiting, "WAIT")
        self.assertContains(waiting, "Menunggu percobaan ulang")
        self.assertContains(waiting, self.progress)
        self.now += timedelta(seconds=1)
        retry = self.form(self.client.get(self.progress), "Coba lagi")
        self.assertEqual(self.client.post(self.url, retry).status_code, 204)
        failed = self.client.get(self.progress)
        self.assert_read_only(failed)
        self.assertNotContains(failed, "hx-get")
        self.assertNotContains(failed, "private")

    def test_review_ready_page_stops_polling(self):
        ready = checkpoint(map(guided, ANGLES), {f"photo-{a}": view(a) for a in ANGLES})
        self.access = replace(self.access, photos=ready.photos)
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(ready))
        response = self.client.get(self.page)
        self.assert_read_only(response)
        self.assertNotContains(response, "hx-get")
        self.assertContains(response, "Siap ditinjau")
        self.assert_no_work()
