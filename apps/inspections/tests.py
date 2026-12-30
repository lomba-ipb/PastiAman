from django.test import SimpleTestCase

from .schemas import CoverageResult
from .tools import check_photo_coverage


class ShoePhotoCoverageTests(SimpleTestCase):
    all_views = ("front", "back", "left", "right", "top", "sole")

    def test_all_six_views_complete_coverage(self):
        result = check_photo_coverage("shoes", self.all_views)

        self.assertEqual(result, CoverageResult(True, 6, 6, ()))

    def test_missing_sole_requires_another_photo(self):
        angles = ["front", "back", "left", "right", "top"]

        result = check_photo_coverage("shoes", angles)

        self.assertEqual(result, CoverageResult(False, 6, 5, ("sole",)))

    def test_missing_views_follow_capture_order(self):
        result = check_photo_coverage("shoes", ["front", "back", "left", "right"])

        self.assertEqual(result, CoverageResult(False, 6, 4, ("top", "sole")))

    def test_no_photos_requires_every_view(self):
        result = check_photo_coverage("shoes", [])

        self.assertEqual(result, CoverageResult(False, 6, 0, self.all_views))

    def test_six_front_photos_cover_only_one_view(self):
        result = check_photo_coverage("shoes", ["front"] * 6)

        self.assertEqual(
            result,
            CoverageResult(False, 6, 1, ("back", "left", "right", "top", "sole")),
        )

    def test_extra_photos_do_not_inflate_complete_coverage(self):
        result = check_photo_coverage("shoes", [*self.all_views, "front", "sole"])

        self.assertEqual(result, CoverageResult(True, 6, 6, ()))

    def test_upload_order_does_not_affect_coverage(self):
        result = check_photo_coverage("shoes", iter(["sole", "top", "back", "left"]))

        self.assertEqual(result, CoverageResult(False, 6, 4, ("front", "right")))

    def test_unsupported_category_is_rejected(self):
        with self.assertRaises(ValueError):
            check_photo_coverage("camera", [])

    def test_unknown_angle_is_rejected_even_after_complete_coverage(self):
        with self.assertRaises(ValueError):
            check_photo_coverage("shoes", [*self.all_views, "diagonal"])

    def test_rechecking_after_another_inspection_returns_the_same_result(self):
        angles = ["front", "back"]
        first = check_photo_coverage("shoes", angles)
        check_photo_coverage("shoes", self.all_views)

        self.assertEqual(check_photo_coverage("shoes", angles), first)
