from dataclasses import replace
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError, connection
from django.test import Client

from integrations.gemini import GeminiUnavailable

from . import agent, persistence, views
from .test_agent import guided, view
from .test_execution_access import ExecutionEndpointCase
from .test_summary import checkpoint


class ExecutionReplayTests(ExecutionEndpointCase):
    def test_missing_malformed_or_duplicate_token_cannot_start_work(self):
        token = self.execution_token
        for value in ([], "", " ", "a" * 42, "b" * 44, "!" * 43, "é" * 43, [token, token],
                      [token, SimpleUploadedFile("token.txt", b"invalid")]):
            with self.subTest(value=value):
                self.post(400, execution_token=value)
        self.post(400, self.url + "?execution_token=" + token, execution_token=[])
        self.assert_no_work()

    def test_permissions_checked_before_token_validation(self):
        self.eligible = False
        self.post(404, execution_token=[])
        self.post(404)
        self.reader.assert_not_called()
        self.assert_no_work()

    def test_modified_or_foreign_tokens_cannot_select_an_attempt(self):
        token = self.execution_token
        modified = ("A" if token[0] != "A" else "B") + token[1:]
        self.post(409, execution_token=modified, step="1")
        for user, run_id, progress in (
            (self.other_seller, self.run.pk, self.initial),
            (self.seller, self.other.pk, self.initial),
            (self.seller, self.run.pk, self.initial.model_copy(update={"deal_id": "other"})),
            (self.seller, self.run.pk, self.initial.model_copy(update={"revision_id": "r0"})),
            (self.seller, self.run.pk, checkpoint([guided("front")])),
        ):
            self.post(409, execution_token=views.presell_execution_token(user, run_id, progress))
        self.assert_no_work()

    def test_same_angle_replacement_requires_new_revision_token(self):
        photo = guided("right").model_copy(update={"evidence_id": "replacement-right"})
        revised = agent.update_presell_evidence(
            self.initial, [photo], deal_id="deal", previous_revision_id="r1", revision_id="r2",
        )
        previous = self.run
        self.run = self.Run.objects.create(**persistence.run_fields(revised))
        self.access = replace(self.access, run_id=self.run.pk, revision_id="r2", photos=revised.photos)
        url = f"/inspeksi/{self.run.pk}/lanjut/"
        self.post(409, url)
        self.assert_no_work()
        fresh = views.presell_execution_token(self.seller, self.run.pk, revised)
        self.post(204, url, execution_token=fresh)
        self.storage.assert_called_once_with(self.access, "replacement-right")
        self.assertEqual(self.reload(previous, self.initial), self.initial)

    def test_second_tab_skips_active_lease_then_rejects_committed_token(self):
        tab = Client(enforce_csrf_checks=True)
        tab.force_login(self.seller)
        csrf = tab.get("/csrf/").content.decode()

        def replay():
            return tab.post(self.url, {"execution_token": self.execution_token}, HTTP_X_CSRFTOKEN=csrf)

        def inspect(*args):
            self.assertEqual(replay().status_code, 204)
            self.assertFalse(self.Step.objects.exists())
            return view("right")

        self.inspect.side_effect = inspect
        self.post(204)
        self.assertEqual(replay().status_code, 409)
        self.storage.assert_called_once_with(self.access, "photo-right")
        self.assertEqual(self.inspect.call_count, 1)
        self.assertEqual(self.Step.objects.count(), 1)

    def test_opaque_token_survives_result_reordering_but_changes_with_findings(self):
        photos = [guided("right"), guided("front"), guided("sole")]
        results = {"photo-right": view("right"), "photo-front": view("front")}
        before = checkpoint(photos, results)
        token = views.presell_execution_token(self.seller, self.run.pk, before)
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        for private in ("photo-right", "photo-front", str(self.run.pk), self.seller.username):
            self.assertNotIn(private, token)
        reordered = checkpoint(photos, dict(reversed(results.items())))
        self.assertEqual(views.presell_execution_token(self.seller, self.run.pk, reordered), token)
        changed = checkpoint(photos, results | {"photo-front": view("front", "POSSIBLE_BLUR")})
        self.assertNotEqual(views.presell_execution_token(self.seller, self.run.pk, changed), token)

    def test_resending_after_lost_response_cannot_inspect_second_photo(self):
        before = checkpoint([guided("right"), guided("sole")])
        self.access = replace(self.access, photos=before.photos)
        self.Run.objects.filter(pk=self.run.pk).update(**persistence.run_fields(before))
        self.execution_token = views.presell_execution_token(self.seller, self.run.pk, before)
        self.inspect.side_effect = [view("right"), view("sole")]
        self.post(204)
        saved = self.Run.objects.values().get(pk=self.run.pk)
        self.post(409)
        self.assertEqual(self.Run.objects.values().get(pk=self.run.pk), saved)
        self.storage.assert_called_once_with(self.access, "photo-right")
        self.assertEqual(self.Step.objects.count(), 1)
        self.assertEqual(self.inspect.call_count, 1)
        fresh = views.presell_execution_token(self.seller, self.run.pk, self.reload(self.run, before))
        self.post(204, execution_token=fresh)
        self.assertEqual(self.Step.objects.get(sequence=2).evidence_id, "photo-sole")

    def test_recorded_failure_invalidates_token_even_for_same_photo_at_retry_deadline(self):
        self.inspect.side_effect = [GeminiUnavailable("private", 90), view("right")]
        self.post(204)
        pending = self.reload(self.run, self.initial)
        fresh = views.presell_execution_token(self.seller, self.run.pk, pending)
        self.now += timedelta(seconds=89)
        self.post(204, execution_token=fresh)
        self.now += timedelta(seconds=1)
        self.post(409)
        self.assertEqual(self.inspect.call_count, 1)
        self.storage.assert_called_once_with(self.access, "photo-right")
        self.post(204, execution_token=fresh)
        self.assertEqual(self.Step.objects.get(sequence=2).outcome, "SUCCEEDED")
        self.post(409, execution_token=fresh)

    def test_rolled_back_save_allows_same_token_to_retry(self):
        def interrupt(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.startswith("INSERT") and self.Step._meta.db_table in sql:
                raise OperationalError("interrupted")
            return result

        with connection.execute_wrapper(interrupt):
            self.post(503)
        self.assertEqual(self.reload(self.run, self.initial), self.initial)
        self.assertFalse(self.Step.objects.exists())
        self.post(204)
        self.assertEqual(self.Step.objects.get().sequence, 1)
        self.post(409)
        self.assertEqual(self.inspect.call_count, 2)
