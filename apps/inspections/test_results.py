from unittest.mock import patch
from uuid import uuid4

from django.template.loader import render_to_string

from integrations.gemini import GeminiUnavailable

from . import agent, persistence, presentation
from .test_agent import ANGLES, DETAIL, SCRATCH, closeup, guided, view
from .test_persistence import InspectionDatabaseCase
from .test_summary import checkpoint


class PersistedResultTests(InspectionDatabaseCase):
    def save_run(self, progress):
        return self.Run.objects.create(**persistence.run_fields(progress))

    def render(self, run, progress, **kwargs):
        row = self.Run.objects.values().get(pk=run.pk)
        steps = list(self.Step.objects.filter(run=run).order_by("-sequence").values())
        with self.assertNumQueries(0), patch.object(agent, "execute_presell_step", side_effect=AssertionError):
            context = presentation.persisted_context(
                row, steps, run_id=run.pk, deal_id="deal", revision_id=progress.revision_id,
                photos=progress.photos, product_name="Sepatu <Uji>", **kwargs,
            )
            return render_to_string("inspections/index.html", context)

    def test_saved_page_has_no_demo_controls_or_photo_fallback(self):
        html = self.render(self.save_run(self.initial), self.initial)
        self.assertIn("Sepatu &lt;Uji&gt;", html)
        for text in ("Data simulasi", "Sepatu Kanvas Navy", "pratinjau", 'id="zoom"', "playback"):
            self.assertNotIn(text, html)

    def test_six_views_render_in_order_without_reexecution_or_internal_details(self):
        progress = checkpoint(map(guided, ANGLES))
        run = self.save_run(progress)
        for angle in ANGLES:
            result = view(angle, defects=[SCRATCH] if angle == "right" else [])
            progress = self.attempt(run, progress, result.model_copy(update={"observation": "private/path"}))
        urls = {"photo-right": "/fixtures/damaged/"}
        html = self.render(run, progress, photo_urls=urls)
        self.assertEqual(self.render(run, progress, photo_urls=urls), html)
        for text in ("Sepatu &lt;Uji&gt;", "/fixtures/damaged/", "6 dari 6 sesuai", "Siap ditinjau",
                     "Kemungkinan goresan.", "1 temuan", "Konfirmasikan temuan"):
            self.assertIn(text, html)
        self.assertLess(html.index("Foto tampak depan"), html.index("Foto sol sepatu"))
        self.assertEqual(html.count('data-kind='), 6)
        for text in ("photo-right", "private/path", "Garis tipis", "inspect_photo_view", "hx-get", "simulasi"):
            self.assertNotIn(text, html)

    def test_empty_run_and_blurry_photo_show_the_required_action(self):
        empty = checkpoint()
        html = self.render(self.save_run(empty), empty)
        self.assertIn("Belum ada aktivitas", html)
        self.assertIn("Unggah foto tampak depan", html)
        self.assertIn("0 dari 6 sesuai", html)
        self.assertNotIn("Perbesar foto", html)
        before = checkpoint([guided("front")])
        run = self.save_run(before)
        html = self.render(run, self.attempt(run, before, view("front", "POSSIBLE_BLUR")))
        self.assertIn("Unggah ulang foto tampak depan", html)
        self.assertIn("1 foto ulang", html)
        self.assertIn("Foto terlihat buram", html)

    def test_retry_deadline_then_recovery_use_the_saved_clock(self):
        run = self.save_run(self.initial)
        pending = self.attempt(run, self.initial, GeminiUnavailable("private error", 90))
        waiting = self.render(run, pending)
        self.assertIn("19.31.30 WIB", waiting)
        self.assertNotIn("private error", waiting)
        done = self.attempt(run, pending, view("right"))
        html = self.render(run, done, photo_urls={"photo-right": "/fixtures/intact/"})
        self.assertIn("/fixtures/intact/", html)
        self.assertNotIn("Percobaan berikutnya", html)
        self.assertLess(html.index("Gagal sementara"), html.index("Selesai"))
        self.assertEqual(html.count("Foto sisi kanan"), 2)

    def test_replacement_keeps_inherited_closeup_without_inventing_events(self):
        old = checkpoint([guided("right"), DETAIL], {
            "photo-right": view("right", defects=[SCRATCH.model_copy(update={"type": "TEAR"})]), "detail": closeup(),
        })
        revised = agent.update_presell_evidence(
            old, [guided("right").model_copy(update={"evidence_id": "new"}), DETAIL],
            deal_id="deal", previous_revision_id="r1", revision_id="r2",
        )
        html = self.render(self.save_run(revised), revised, photo_urls={"photo-right": "/obsolete/"})
        self.assertIn("1 temuan", html)
        self.assertIn("Foto detail", html)
        self.assertIn("Kemungkinan goresan.", html)
        self.assertIn("Belum ada aktivitas", html)
        for text in ("Detail ujung sepatu", "Kanvas sobek", "sobekan", "/obsolete/"):
            self.assertNotIn(text, html)

    def test_inherited_view_and_retake_keep_coverage_and_reason_without_activity(self):
        progress = checkpoint([guided("right"), guided("top")], {
            "photo-right": view("right"), "photo-top": view("top", "POSSIBLE_BLUR"),
        })
        html = self.render(self.save_run(progress), progress)
        self.assertIn("1 dari 6 sesuai", html)
        self.assertIn("1 foto ulang", html)
        self.assertIn("Foto terlihat buram", html)
        self.assertIn("Belum ada aktivitas", html)

    def test_bad_scope_or_history_cannot_produce_a_partial_page(self):
        run = self.save_run(self.initial)
        self.attempt(run, self.initial, view("right"))
        row = self.Run.objects.values().get(pk=run.pk)
        step = self.Step.objects.values().get(run=run)
        for saved, steps in (
            (None, []), (row | {"deal_id": "other"}, []), (row | {"revision_id": "other"}, []),
            (row | {"checkpoint": {"private": "bad"}}, []), (row, [step, step]),
            (row, [step | {"run_id": uuid4()}]), (row, [step | {"evidence_id": "other"}]),
            (row, [step | {"record": {"private": "bad"}}]),
        ):
            with self.assertRaisesRegex(ValueError, "^Invalid saved inspection$"):
                presentation.persisted_context(saved, steps, run_id=run.pk, deal_id="deal", revision_id="r1",
                                               photos=self.initial.photos, product_name="Sepatu Uji")
