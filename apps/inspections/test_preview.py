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
