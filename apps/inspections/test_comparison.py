from unittest.mock import Mock, patch

from integrations.gemini import InvalidGeminiResponse

from . import agent, schemas, tools
from .test_agent import SCRATCH, guided, view
from .test_gemini import SIDE, assessments
from .test_pairing import PostsellPairingCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE


class ComparisonTests(PostsellPairingCase):
    def setUp(self):
        super().setUp()
        self.pairing = self.pair()
        self.baseline = schemas.PresellProgress(
            deal_id="deal", revision_id="r2", photos=self.revision.photos,
            results={"photo-right": view("right", defects=[SCRATCH])},
        )
        self.coverage = self.enterContext(patch("integrations.gemini.request_image_function"))
        self.coverage.return_value = ("record_view_observations", {
            "item_visible": True, "observed_angle": "right", "regions": assessments(SIDE),
        })
        self.rows = [dict(region=r, observation="NO_VISIBLE_CHANGE") for r in SIDE]

    def eligible(self, path=INTACT_SHOE):
        storage = Mock(return_value=path.read_bytes())
        decision = agent.inspect_postsell_pair(self.pairing, "right", self.baseline, storage)
        storage.assert_called_once_with("delivery-right")
        self.coverage.side_effect = AssertionError("Comparison validation must stay offline")
        return decision

    def test_generated_delivery_links_known_and_possible_new_damage_to_the_pair(self):
        decision = self.eligible(DAMAGED_SHOE)
        original = decision.model_dump()
        self.rows[0].update(observation="APPROVED_DEFECT_VISIBLE", defect_type="SCRATCH", known_defect_index=0)
        self.rows[3].update(observation="DEFECT_ONLY_ON_DELIVERY", defect_type="SEPARATION")
        args = {"observations": self.rows}
        result = tools.record_comparison_observations(self.pairing, decision, args)
        self.assertEqual((result.deal_id, result.revision_id), ("deal", "r2"))
        self.assertEqual([(f.region, f.classification) for f in result.findings], [
            ("TOE", "KNOWN_DEFECT"), ("HEEL", "UNCHANGED"), ("SIDE_PANEL", "UNCHANGED"),
            ("MIDSOLE", "POSSIBLE_NEW_DEFECT"),
        ])
        for finding in result.findings:
            self.assertEqual((finding.angle, finding.presell_id, finding.postsell_id),
                             ("right", "photo-right", "delivery-right"))
            self.assertTrue(finding.description.strip())
        self.assertEqual(result.findings[0].known_defect, self.revision.known_defects[0])
        self.assertEqual(result.findings[0].known_defect.visibility, "UNCERTAIN")
        self.assertEqual(result.findings[3].defect_type, "SEPARATION")
        self.assertIsNone(result.findings[3].known_defect)
        self.assertEqual(tools.record_comparison_observations(self.pairing, decision, args), result)
        self.assertEqual(decision.model_dump(), original)

    def test_lighting_and_unclear_detail_do_not_establish_damage_or_item_mismatch(self):
        decision = self.eligible()
        self.rows[0].update(observation="LIGHTING_DIFFERENCE")
        self.rows[1].update(observation="UNCLEAR_DETAIL")
        self.rows[2].update(observation="DESIGN_DIFFERENCE")
        result = tools.record_comparison_observations(self.pairing, decision, {"observations": self.rows})
        self.assertEqual([f.classification for f in result.findings], [
            "INSUFFICIENT_EVIDENCE", "INSUFFICIENT_EVIDENCE", "POSSIBLE_ITEM_MISMATCH", "UNCHANGED",
        ])
        self.assertTrue(all(f.defect_type is None for f in result.findings))

    def test_reject_missing_duplicate_unrelated_or_injected_observations_as_a_whole(self):
        decision = self.eligible()
        for args in (
            {}, {"observations": []}, {"observations": self.rows[:-1]},
            {"observations": [*self.rows, self.rows[0]]}, {"observations": self.rows, "fault": "buyer"},
        ):
            with self.subTest(args=args), self.assertRaises(InvalidGeminiResponse):
                tools.record_comparison_observations(self.pairing, decision, args)
        for change in (
            {"region": "HEEL_TREAD"}, {"region": "TOE"}, {"observation": "FRAUD"},
            {"classification": "UNCHANGED"}, {"description": "Penjual bersalah."},
            {"presell_id": "other"}, {"postsell_id": "other"}, {"angle": "left"},
            {"defect_type": "SCRATCH"}, {"known_defect_index": 0},
            {"observation": "DEFECT_ONLY_ON_DELIVERY"},
            {"observation": "DEFECT_ONLY_ON_DELIVERY", "defect_type": "TEAR", "known_defect_index": 0},
            {"observation": "LIGHTING_DIFFERENCE", "defect_type": "STAIN"},
        ):
            with self.subTest(change=change), self.assertRaises(InvalidGeminiResponse):
                rows = [*self.rows[:-1], self.rows[-1] | change]
                tools.record_comparison_observations(self.pairing, decision, {"observations": rows})

    def test_known_damage_requires_a_matching_approved_reference_on_this_photo(self):
        other = schemas.SummaryFinding(**guided("left").model_dump(), **SCRATCH.model_dump())
        revision = self.revision.model_copy(update={"known_defects": (*self.revision.known_defects, other)})
        self.pairing = self.pair(revision=revision)
        decision = self.eligible()
        self.rows[0].update(observation="APPROVED_DEFECT_VISIBLE", defect_type="SCRATCH")
        for index, defect in ((None, "SCRATCH"), (-1, "SCRATCH"), (False, "SCRATCH"), (2, "SCRATCH"),
                              (1, "SCRATCH"), (0, "TEAR"), (0, None)):
            with self.subTest(index=index, defect=defect), self.assertRaises(InvalidGeminiResponse):
                self.rows[0].update(known_defect_index=index, defect_type=defect)
                tools.record_comparison_observations(self.pairing, decision, {"observations": self.rows})

    def test_one_approved_scratch_cannot_be_reused_for_two_regions(self):
        decision = self.eligible()
        for row in self.rows[:2]:
            row.update(observation="APPROVED_DEFECT_VISIBLE", defect_type="SCRATCH", known_defect_index=0)
        with self.assertRaises(InvalidGeminiResponse):
            tools.record_comparison_observations(self.pairing, decision, {"observations": self.rows})

    def test_only_comparable_pairs_can_produce_findings(self):
        for pairing, angle, data in (
            (self.pair(postsell=()), "right", None), (self.pairing, "left", None),
            (self.pairing, "right", b""),
        ):
            with self.subTest(angle=angle, data=data):
                decision = agent.inspect_postsell_pair(pairing, angle, self.baseline, Mock(return_value=data))
                with self.assertRaises(ValueError):
                    tools.record_comparison_observations(pairing, decision, {"observations": self.rows})
        self.coverage.return_value[1]["observed_angle"] = "left"
        decision = self.eligible()
        with self.assertRaises(ValueError):
            tools.record_comparison_observations(self.pairing, decision, {"observations": self.rows})

    def test_a_ready_status_cannot_override_a_partial_region(self):
        decision = self.eligible()
        decision.delivery.report.regions[0] = schemas.RegionAssessment(region="TOE", status="PARTIAL")
        with self.assertRaises(ValueError):
            tools.record_comparison_observations(self.pairing, decision, {"observations": self.rows})

    def test_reject_stale_decisions_after_a_change_of_scope_photo_or_approved_defects(self):
        decision = self.eligible()
        replacement = self.after[3].model_copy(update={"evidence_id": "replacement"})
        for pairing in (
            self.pairing.model_copy(update={"deal_id": "other"}),
            self.pairing.model_copy(update={"revision_id": "old"}),
            self.pair(postsell=(replacement,)),
            self.pair(revision=self.revision.model_copy(update={"known_defects": ()})),
        ):
            with self.subTest(pairing=pairing), self.assertRaises(ValueError):
                tools.record_comparison_observations(pairing, decision, {"observations": self.rows})
