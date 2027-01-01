from dataclasses import replace
from datetime import timedelta
from types import ModuleType
from unittest.mock import Mock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import override_settings
from django.urls import Resolver404, include, path, resolve

from integrations import storage
from integrations.gemini import GeminiConfigurationError, GeminiUnavailable

from . import agent, persistence, services, views
from .test_agent import ANGLES, DETAIL, SCRATCH, guided, view
from .test_persistence import InspectionDatabaseCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE
from .test_summary import checkpoint


@override_settings(SUPABASE_URL="https://storage.example.test")
class SavedAccessTests(InspectionDatabaseCase):
    def setUp(self):
        super().setUp()
        users = get_user_model().objects
        self.seller, self.buyer, self.other_seller, self.other_buyer, self.outsider = (
            users.create_user(username=name) for name in ("seller", "buyer", "seller2", "buyer2", "outsider")
        )
        self.before = checkpoint(map(guided, ANGLES))
        self.run = self.Run.objects.create(**persistence.run_fields(self.before))
        other = self.before.model_copy(update={"deal_id": "other", "revision_id": "r2"})
        self.other = self.Run.objects.create(**persistence.run_fields(other))
        self.members = {
            self.run.pk: (self.seller, self.buyer, self.before),
            self.other.pk: (self.other_seller, self.other_buyer, other),
        }
        self.shared = True
        self.page = f"/inspeksi/{self.run.pk}/"
        self.progress = self.page + "progres/"
        self.photo = self.page + "foto/"
        self.cover_id = "photo-right"
        self.sign = Mock(side_effect=self.issue_photo)
        self.clock = self.now
        self.links = {}
        self.reader = Mock(side_effect=self.load_rows)
        options = {"authorize": self.authorize, "load_rows": self.reader}
        routes = ModuleType("test_inspection_urls")
        routes.urlpatterns = [
            path("inspeksi/<uuid:run_id>/", views.saved_result, options),
            path("inspeksi/<uuid:run_id>/progres/", views.saved_result, options | {"fragment": True},
                 name="saved-progress"),
            path("inspeksi/<uuid:run_id>/foto/", views.saved_photo,
                 options | {"sign": self.sign, "clock": lambda: self.clock}, name="saved-photo"),
            path("", include("config.urls")),
        ]
        self.enterContext(self.settings(ROOT_URLCONF=routes))

    def issue_photo(self, access, *, expires_in):
        url = f"https://storage.example.test/read?token=mock-{len(self.links)}"
        expires = self.clock + timedelta(seconds=expires_in)
        self.links[url] = (expires, INTACT_SHOE if access.run_id == self.run.pk else DAMAGED_SHOE)
        return storage.SignedPhoto(access.run_id, access.cover_id, url, expires)

    def download(self, url):
        expires, path = self.links[url]
        if self.clock >= expires:
            raise PermissionDenied
        return path.read_bytes()

    def authorize(self, user, run_id):
        self.assertTrue(user.is_authenticated)
        if run_id not in self.members:
            return None
        seller, buyer, scope = self.members[run_id]
        if user == seller or (user == buyer and self.shared):
            return views.PresellAccess(run_id, scope.deal_id, scope.revision_id, scope.photos,
                                       "Sepatu pribadi", self.cover_id)

    def load_rows(self, access):
        row = self.Run.objects.filter(pk=access.run_id, deal_id=access.deal_id,
                                      revision_id=access.revision_id).values().first()
        return row, self.Step.objects.filter(run_id=access.run_id).values()

    def assert_denied(self, page):
        for url, headers in ((page, {}), (page + "progres/", {"HX-Request": "true"}), (page + "foto/", {})):
            response = self.client.get(url, {"role": "seller", "deal_id": "deal"}, headers=headers)
            self.assertEqual((response.status_code, response.content), (404, b""))
            self.assertIn("no-store", response["Cache-Control"])
        self.sign.assert_not_called()

    @override_settings(ROOT_URLCONF="config.urls")
    def test_no_production_routes(self):
        for url in (self.page, self.progress, self.photo):
            with self.assertRaises(Resolver404):
                resolve(url)

    @override_settings(DEBUG=True)
    def test_localhost_and_forged_parameters_cannot_bypass_permissions(self):
        self.assert_denied(self.page)
        for user in (self.other_seller, self.other_buyer, self.outsider):
            self.client.force_login(user)
            self.assert_denied(self.page)
        self.client.force_login(self.seller)
        self.assert_denied(f"/inspeksi/{self.other.pk}/")
        self.assert_denied(f"/inspeksi/{uuid4()}/")
        self.reader.assert_not_called()

    def test_draft_sharing_revocation_and_session_expiry(self):
        self.shared = False
        self.client.force_login(self.seller)
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.client.force_login(self.buyer)
        self.assert_denied(self.page)
        self.shared = True
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.assertEqual(self.client.get(self.progress).status_code, 200)
        self.shared = False
        self.assert_denied(self.page)
        self.shared = True
        self.client.logout()
        self.assert_denied(self.page)

    def test_only_safe_requests_and_latest_saved_results(self):
        self.client.force_login(self.seller)
        for url in (self.page, self.progress):
            self.assertEqual(self.client.post(url).status_code, 405)
            self.assertEqual(self.client.head(url).status_code, 200)
        page = self.client.get(self.page, {"step": "6", "scenario": "ready", "revision_id": "r2"})
        self.assertContains(page, "0 dari 6 sesuai")
        self.assertContains(page, "Tunggu hingga semua foto selesai diperiksa.")
        self.assertContains(page, self.photo)
        self.assertContains(page, self.progress)
        self.assertIn("no-store", page["Cache-Control"])
        self.attempt(self.run, self.before, view("front", defects=[SCRATCH]))
        saved = self.Run.objects.values().get(pk=self.run.pk)
        with patch.object(agent, "execute_presell_step", side_effect=AssertionError):
            fragment = self.client.get(self.progress, HTTP_HX_REQUEST="true")
            self.assertEqual(self.client.get(self.progress).content, fragment.content)
        self.assertEqual(self.Run.objects.values().get(pk=self.run.pk), saved)
        self.assertEqual(self.Step.objects.count(), 1)
        self.assertContains(fragment, "1 dari 6 sesuai")
        self.assertContains(fragment, "Tunggu hingga semua foto selesai diperiksa.")
        self.assertContains(fragment, "Kemungkinan goresan.")
        self.assertNotContains(fragment, "<header")
        self.assertNotContains(fragment, self.photo)
        self.sign.assert_not_called()
        for response in (page, fragment):
            for text in ("simulasi", "photo-front", "inspect_photo_view", "Garis tipis", "pratinjau"):
                self.assertNotContains(response, text)

    def test_reading_results_does_not_expose_or_release_a_lease(self):
        self.client.force_login(self.buyer)
        token = services.acquire_presell_lease(self.run, self.before, now=self.clock)
        for response in (self.client.get(self.page), self.client.get(self.progress, HTTP_HX_REQUEST="true")):
            self.assertNotContains(response, str(token))
            self.assertNotContains(response, token.hex)
        self.assertTrue(services.release_presell_lease(self.run, token, now=self.clock))

    def test_polling_continues_during_retry_and_stops_at_each_ending(self):
        self.client.force_login(self.seller)
        before = checkpoint(self.before.photos, {f"photo-{a}": view(a) for a in ANGLES[:-1]})
        for result, state in (
            (GeminiUnavailable("private"), "RETRY_PENDING"), (view("sole"), "READY_FOR_REVIEW"),
            (view("sole", "POSSIBLE_BLUR"), "NEEDS_EVIDENCE"), (GeminiConfigurationError("private"), "FAILED"),
        ):
            self.Step.objects.all().delete()
            self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(before))
            self.attempt(self.run, before, result)
            fragment = self.client.get(self.progress)
            self.assertContains(fragment, f'data-action="{state}"')
            self.assertContains(fragment, "hx-get", count=int(state == "RETRY_PENDING"))
            self.assertNotContains(fragment, "private")

    def test_scope_and_record_must_agree_even_after_permission_is_granted(self):
        self.client.force_login(self.seller)
        self.reader.side_effect = None
        row = self.Run.objects.values().get(pk=self.run.pk)
        for change in ({"id": self.other.pk}, {"revision_id": "r2"}, {"deal_id": "other"}, {"stage": "POSTSELL"}):
            self.reader.return_value = (row | change, [])
            self.assert_denied(self.page)
        self.reader.return_value = (row, [])
        self.members[self.run.pk] = (self.seller, self.buyer, self.initial)
        self.assert_denied(self.page)

    def test_invalid_checkpoint_and_foreign_evidence_fail_closed(self):
        self.client.force_login(self.seller)
        self.attempt(self.run, self.before, view("front"))
        self.Step.objects.update(evidence_id="foreign")
        self.assert_denied(self.page)
        self.Step.objects.all().delete()
        self.Run.objects.filter(pk=self.run.pk).update(checkpoint={"private": "corrupt"})
        self.assert_denied(self.page)

    def test_private_cover_expires_and_renewal_rechecks_access(self):
        self.client.force_login(self.buyer)
        first = self.client.get(self.photo, {"evidence_id": "foreign", "expires_in": "9999"})
        self.assertEqual(first.status_code, 302)
        self.assertIn("no-store", first["Cache-Control"])
        self.assertEqual(first["Referrer-Policy"], "no-referrer")
        self.assertEqual(self.sign.call_args.args[0].cover_id, "photo-right")
        self.clock += timedelta(seconds=59)
        self.assertEqual(self.download(first.url), INTACT_SHOE.read_bytes())
        self.clock += timedelta(seconds=1)
        with self.assertRaises(PermissionDenied):
            self.download(first.url)
        for _ in range(2):
            self.assertNotContains(self.client.get(self.progress), "token=")
        self.assertEqual(self.sign.call_count, 1)
        fresh = self.client.get(self.photo)
        self.assertNotEqual(first.url, fresh.url)
        self.assertEqual(self.download(fresh.url), INTACT_SHOE.read_bytes())
        self.shared = False
        self.assertEqual(self.client.get(self.photo).status_code, 404)
        self.assertEqual(self.sign.call_count, 2)

    def test_same_evidence_identifier_on_another_run_uses_its_own_original(self):
        self.client.force_login(self.other_seller)
        photo = self.client.get(f"/inspeksi/{self.other.pk}/foto/")
        self.assertEqual(self.download(photo.url), DAMAGED_SHOE.read_bytes())
        self.client.force_login(self.seller)
        other = self.authorize(self.other_seller, self.other.pk)
        self.sign.side_effect = [self.issue_photo(other, expires_in=60)]
        response = self.client.get(self.photo)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("Location", response)

    def test_no_signing_for_invalid_cover_or_unsupported_method(self):
        self.client.force_login(self.seller)
        self.assertEqual(self.client.post(self.photo).status_code, 405)
        self.assertEqual(self.client.head(self.photo).status_code, 405)
        for self.cover_id in (None, "retired"):
            self.assertNotContains(self.client.get(self.page), self.photo)
            self.assertEqual(self.client.get(self.photo).status_code, 404)
        before = checkpoint([DETAIL])
        self.members[self.run.pk] = (self.seller, self.buyer, before)
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(before))
        self.cover_id = DETAIL.evidence_id
        self.assertEqual(self.client.get(self.photo).status_code, 404)
        self.sign.assert_not_called()

    def test_storage_outage_or_bad_response_keeps_results_readable(self):
        self.client.force_login(self.seller)
        self.attempt(self.run, self.before, view("front", defects=[SCRATCH]))
        url = "https://storage.example.test/read?token=private"
        valid = self.clock + timedelta(seconds=60)
        link = storage.SignedPhoto(self.run.pk, self.cover_id, url, valid)
        for result, status in (
            (OSError("private"), 503), (PermissionDenied(), 404), (FileNotFoundError(), 404),
            (None, 503), (replace(link, evidence_id="foreign"), 503),
            (replace(link, expires_at=self.clock), 503),
            (replace(link, expires_at=valid + timedelta(seconds=1)), 503),
            (replace(link, url="https://other.example.test/read"), 503),
            (replace(link, url="http://storage.example.test/read"), 503),
        ):
            self.sign.side_effect = [result]
            response = self.client.get(self.photo)
            self.assertEqual((response.status_code, response.content), (status, b""))
            self.assertNotIn("Location", response)
            self.assertIn("no-store", response["Cache-Control"])
        page = self.client.get(self.page)
        self.assertContains(page, "Kemungkinan goresan.")
        self.assertContains(page, "Muat ulang foto")
        self.assertNotContains(page, "private")
