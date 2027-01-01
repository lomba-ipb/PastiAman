from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from .test_quality import DAMAGED_SHOE, INTACT_SHOE


@override_settings(DEBUG=True)
class InspectionPreviewTests(SimpleTestCase):
    def setUp(self):
        self.url = reverse("inspections:preview")
        self.photo = reverse("inspections:photo", args=["damaged"])

    def test_page_and_photographs_are_read_only_and_local_even_with_forwarded_headers(self):
        for url in (self.url, self.photo):
            self.assertEqual(self.client.post(url).status_code, 405)
            remote = self.client.get(url, REMOTE_ADDR="192.0.2.1", HTTP_X_FORWARDED_FOR="127.0.0.1")
            self.assertEqual(remote.status_code, 404)
            with self.settings(DEBUG=False):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_only_named_scenarios_and_generated_photos_are_available(self):
        self.assertEqual(self.client.get(self.url, {"scenario": "unknown"}).status_code, 404)
        self.assertEqual(self.client.get(reverse("inspections:photo", args=[".env"])).status_code, 404)
        for name, path in (("intact", INTACT_SHOE), ("damaged", DAMAGED_SHOE)):
            response = self.client.get(reverse("inspections:photo", args=[name]), REMOTE_ADDR="::1")
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(b"".join(response.streaming_content), path.read_bytes())

    @patch("apps.inspections.tools.inspect_photo_view", side_effect=AssertionError("Live inspection"))
    def test_scenarios_render_derived_coverage_without_live_inspection(self, inspect):
        for scenario, count, label in (
            ("empty", 0, "Belum diunggah"), ("pending", 0, "Menunggu pemeriksaan"),
            ("progress", 3, "Pemeriksaan berlangsung"), ("damage", 6, "Ada temuan"),
            ("retake", 5, "Foto ulang"), ("retry", 5, "Menunggu percobaan ulang"),
            ("failed", 5, "Pemeriksaan gagal"), ("ready", 6, "Siap ditinjau"),
            ("recovered", 6, "Gagal sementara"), ("uncertain", 6, "Perlu dikonfirmasi"),
        ):
            with self.subTest(scenario=scenario):
                page = self.client.get(self.url, {"scenario": scenario})
                self.assertContains(page, "Data simulasi")
                self.assertContains(page, label)
                self.assertContains(page, f'value="{count}" max="6"')
                self.assertContains(page, 'data-angle=', count=6)
                self.assertNotContains(page, "evidence_id")
                self.assertNotContains(page, "EVIDENCE_UNAVAILABLE")
                self.assertIn("no-store", page["Cache-Control"])
        inspect.assert_not_called()

    def test_optional_detail_is_separate_from_the_six_required_angles(self):
        page = self.client.get(self.url)
        self.assertContains(page, self.photo)
        self.assertContains(page, "2 temuan")
        self.assertContains(page, "Foto detail")
        self.assertContains(page, "Sobekan")
        ready = self.client.get(self.url, {"scenario": "ready"})
        self.assertContains(ready, reverse("inspections:photo", args=["intact"]))
        self.assertNotContains(ready, "Foto detail")

    def test_empty_and_pending_explain_next_steps_without_listing_attempts(self):
        for scenario, guidance in (("empty", "Unggah foto tampak depan."), ("pending", "Mulai pemeriksaan")):
            page = self.client.get(self.url, {"scenario": scenario})
            self.assertContains(page, "Langkah selanjutnya")
            self.assertContains(page, guidance)
            self.assertContains(page, "Belum ada aktivitas")
            self.assertNotContains(page, "<time ")
            self.assertFalse(page.context["timeline"].entries)

    @patch("apps.inspections.tools.inspect_defect_closeup", side_effect=AssertionError("Live close-up"))
    def test_timeline_only_shows_recorded_attempts_and_safe_descriptions(self, inspect):
        for scenario, count, description in (
            ("progress", 3, "Foto sisi kiri"), ("damage", 7, "Indikasi sobekan."),
            ("retake", 7, "Unggah ulang foto tampak atas."), ("ready", 6, "Tinjau foto dan hasil pemeriksaan"),
            ("uncertain", 6, "Kemungkinan noda."),
        ):
            with self.subTest(scenario=scenario):
                page = self.client.get(self.url, {"scenario": scenario})
                self.assertContains(page, "Aktivitas Agen")
                self.assertContains(page, description)
                self.assertContains(page, "<time ", count=count)
                self.assertContains(page, "10.32.01 WIB")
                entries = page.context["timeline"].entries
                self.assertEqual([e.sequence for e in entries], list(range(1, count + 1)))
                if scenario == "uncertain":
                    self.assertContains(page, "Konfirmasikan temuan")
                for internal in ("inspect_photo_view", "inspect_defect_closeup", "record_view_observations",
                                 "record_closeup_observations", "POSSIBLE_BLUR", "Noda pada sol."):
                    self.assertNotContains(page, internal)
        inspect.assert_not_called()

    def test_simulated_retry_deadline_and_recovery_show_both_attempts_in_order(self):
        pending = self.client.get(self.url, {"scenario": "retry"})
        self.assertIn("Foto belum dapat diakses.", pending.context["timeline"].next_action)
        self.assertContains(pending, "Percobaan berikutnya")
        self.assertContains(pending, "10.32.21 WIB")
        self.assertContains(pending, "Foto sol sepatu", count=1)
        recovered = self.client.get(self.url, {"scenario": "recovered"})
        self.assertNotContains(recovered, "Percobaan berikutnya")
        self.assertContains(recovered, "Foto sol sepatu", count=2)
        self.assertContains(recovered, "<time ", count=7)
        html = recovered.content.decode()
        self.assertLess(html.index("10.32.16 WIB"), html.index("10.32.21 WIB"))
        self.assertLess(html.index("Gagal sementara"), html.rindex("Selesai"))
        self.assertEqual(recovered.context["timeline"].entries[-1].started_at, pending.context["timeline"].retry_at)
        failed = self.client.get(self.url, {"scenario": "failed"})
        self.assertContains(failed, "Foto tidak ditemukan.")
        self.assertContains(failed, "<time ", count=6)
        self.assertNotContains(failed, "Percobaan berikutnya")
        self.assertNotContains(failed, "Gagal sementara")


@override_settings(DEBUG=True)
class InspectionPlaybackTests(SimpleTestCase):
    url = "/inspeksi/pratinjau/progres/"

    def frame(self, scenario, step, **headers):
        return self.client.get(self.url, {"scenario": scenario, "step": step}, **headers)

    def test_only_playable_scenarios_offer_start_on_the_static_preview(self):
        for scenario in ("ready", "damage", "retake", "uncertain", "recovered", "failed"):
            page = self.client.get(reverse("inspections:preview"), {"scenario": scenario})
            self.assertContains(page, "Mulai simulasi")
            self.assertContains(page, f"scenario={scenario}&amp;step=0")
            self.assertNotContains(page, "load delay:")
        for scenario in ("pending", "empty", "progress", "retry"):
            self.assertNotContains(self.client.get(reverse("inspections:preview"), {"scenario": scenario}),
                                   "Mulai simulasi")

    def test_progress_is_local_read_only_and_bounded(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)
        self.assertEqual(self.frame("ready", 1, REMOTE_ADDR="192.0.2.1", HTTP_X_FORWARDED_FOR="::1").status_code, 404)
        with self.settings(DEBUG=False):
            self.assertEqual(self.frame("ready", 1).status_code, 404)
        for scenario, step in (("unknown", 1), ("progress", 1), ("retry", 0), ("ready", -1),
                               ("ready", 7), ("damage", 8), ("ready", "x"), ("ready", "9" * 5000)):
            self.assertEqual(self.frame(scenario, step).status_code, 404)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    @patch("apps.inspections.tools.inspect_photo_view", side_effect=AssertionError("Live inspection"))
    @patch("apps.inspections.tools.inspect_defect_closeup", side_effect=AssertionError("Live close-up"))
    def test_retake_reveals_only_completed_attempts(self, *_):
        for step, coverage in enumerate((0, 1, 2, 3, 4, 4, 5, 5)):
            page = self.frame("retake", step)
            self.assertContains(page, f'value="{coverage}" max="6"')
            self.assertContains(page, 'data-kind=', count=step)
            self.assertContains(page, "Indikasi noda.", count=int(step >= 4))
            self.assertContains(page, 'data-kind="retake"', count=int(step >= 5))
            self.assertContains(page, "<strong>Foto detail</strong>", count=int(step == 7))
            self.assertNotContains(page, "<header")
            self.assertIn("no-store", page["Cache-Control"])
            if step < 7:
                self.assertContains(page, "load delay:3s")
                self.assertContains(page, f"scenario=retake&amp;step={step + 1}")
            else:
                self.assertContains(page, "Unggah ulang foto tampak atas.")

    def test_playback_names_the_current_photo_without_exposing_its_result(self):
        self.assertContains(self.frame("ready", 0), "Memeriksa foto tampak depan")
        self.assertContains(self.frame("retake", 4), "Memeriksa foto tampak atas")
        closeup = self.frame("damage", 6)
        self.assertContains(closeup, "Memeriksa foto detail")
        self.assertNotContains(closeup, "sobekan")
        self.assertContains(self.frame("recovered", 6), "5 detik")

    def test_retry_waits_until_deadline_and_repeated_reads_are_identical(self):
        waiting = self.frame("recovered", 6)
        self.assertContains(waiting, "10.32.21 WIB")
        self.assertContains(waiting, "load delay:5s")
        self.assertContains(waiting, "Foto sol sepatu", count=1)
        self.assertEqual(self.frame("recovered", 6).content, waiting.content)
        recovered = self.frame("recovered", 7)
        self.assertContains(recovered, "Foto sol sepatu", count=2)
        self.assertNotContains(recovered, "Percobaan berikutnya")

    def test_all_endings_stop_and_allow_replay(self):
        for scenario, step, label in (
            ("ready", 6, "Siap ditinjau"), ("damage", 7, "Indikasi sobekan."),
            ("retake", 7, "Foto perlu dilengkapi"), ("uncertain", 6, "Kemungkinan noda."),
            ("recovered", 7, "Gagal sementara"), ("failed", 6, "Foto tidak ditemukan."),
        ):
            page = self.frame(scenario, step)
            self.assertContains(page, label)
            self.assertContains(page, "Ulangi simulasi")
            self.assertContains(page, f"scenario={scenario}&amp;step=0")
            self.assertNotContains(page, "load delay:")
