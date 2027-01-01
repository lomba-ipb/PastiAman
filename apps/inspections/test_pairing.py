from django.test import SimpleTestCase

from . import schemas, tools
from .test_agent import ANGLES, SCRATCH, guided


class PostsellPairingCase(SimpleTestCase):
    def setUp(self):
        self.deal = schemas.ComparisonDeal(
            deal_id="deal", locked_revision_id="r2", buyer_id="buyer", seller_id="seller",
        )
        self.revision = schemas.ComparisonRevision(
            deal_id="deal", revision_id="r2", locked=True, category="shoes",
            photos=tuple(map(guided, ANGLES)),
            known_defects=(schemas.SummaryFinding(**guided("right").model_dump(), **SCRATCH.model_dump()),),
        )
        self.approvals = tuple(
            schemas.RevisionApproval(deal_id="deal", revision_id="r2", user_id=user, approved=True)
            for user in ("buyer", "seller")
        )
        self.before = tuple(self.photo("PRESELL", angle) for angle in ANGLES)
        self.after = tuple(self.photo("POSTSELL", angle) for angle in ANGLES)

    def photo(self, stage, angle):
        before = stage == "PRESELL"
        return schemas.ComparisonEvidence(
            deal_id="deal", revision_id="r2", stage=stage, uploader_id="seller" if before else "buyer",
            evidence_id=("photo-" if before else "delivery-") + (angle or "detail"),
            kind="GUIDED" if angle else "CLOSEUP", angle=angle,
        )

    def pair(self, **overrides):
        inputs = dict(deal=self.deal, revision=self.revision, approvals=self.approvals,
                      presell=self.before, postsell=self.after)
        return tools.pair_postsell_photos(**(inputs | overrides))


class PostsellPairingTests(PostsellPairingCase):
    def test_pairs_follow_capture_order_and_preserve_approved_defects(self):
        original = self.revision.model_dump()
        result = self.pair(presell=reversed(self.before), postsell=self.after[3:] + self.after[:3])
        self.assertEqual((result.deal_id, result.revision_id), ("deal", "r2"))
        self.assertEqual([(p.angle, p.presell_id, p.postsell_id, p.status) for p in result.pairs], [
            (angle, f"photo-{angle}", f"delivery-{angle}", "PAIRED") for angle in ANGLES
        ])
        self.assertEqual(result.known_defects, self.revision.known_defects)
        self.assertEqual(result.missing_angles, ())
        self.assertEqual(self.revision.model_dump(), original)
        self.assertEqual(result, self.pair())

    def test_missing_delivery_views_keep_their_baseline_in_capture_order(self):
        for missing in (("sole",), ("back", "right", "top"), ANGLES):
            with self.subTest(missing=missing):
                result = self.pair(postsell=(p for p in self.after if p.angle not in missing))
                self.assertEqual(result.missing_angles, missing)
                self.assertEqual(len(result.pairs), 6)
                for pair in result.pairs:
                    if pair.angle in missing:
                        self.assertEqual(pair.status, "MISSING_POSTSELL")
                        self.assertIsNone(pair.postsell_id)
                        self.assertEqual(pair.presell_id, f"photo-{pair.angle}")

    def test_details_stay_separate_and_never_fill_a_missing_view(self):
        detail = schemas.InspectionPhoto(evidence_id="photo-detail", kind="CLOSEUP")
        result = self.pair(
            revision=self.revision.model_copy(update={"photos": (*self.revision.photos, detail)}),
            presell=(*self.before, self.photo("PRESELL", None)),
            postsell=(*self.after[:-1], self.photo("POSTSELL", None)),
        )
        self.assertEqual(result.presell_closeup_ids, ("photo-detail",))
        self.assertEqual(result.postsell_closeup_ids, ("delivery-detail",))
        self.assertEqual(result.missing_angles, ("sole",))

    def test_both_distinct_participants_must_approve_this_exact_revision(self):
        buyer, seller = self.approvals
        for approvals in (
            (), (buyer,), (seller,), (seller, seller), (buyer, seller, buyer),
            (buyer, seller.model_copy(update={"approved": False})),
            (buyer.model_copy(update={"revision_id": "r1"}), seller),
            (buyer, seller.model_copy(update={"deal_id": "other"})),
            (buyer, seller.model_copy(update={"user_id": "outsider"})),
        ):
            with self.subTest(approvals=approvals), self.assertRaises(ValueError):
                self.pair(approvals=approvals)
        with self.assertRaises(ValueError):
            self.pair(deal=self.deal.model_copy(update={"buyer_id": "seller"}), approvals=(seller, seller))

    def test_truthy_strings_cannot_authorize_a_comparison(self):
        # model_copy skips Pydantic validation, as can a malformed internal fixture.
        with self.assertRaises(ValueError):
            self.pair(revision=self.revision.model_copy(update={"locked": "false"}))
        buyer, seller = self.approvals
        with self.assertRaises(ValueError):
            self.pair(approvals=(buyer, seller.model_copy(update={"approved": "false"})))

    def test_reject_unlocked_superseded_or_foreign_baseline(self):
        for update in ({"locked": False}, {"deal_id": "other"}, {"revision_id": "r1"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.pair(revision=self.revision.model_copy(update=update))
        with self.assertRaises(ValueError):
            self.pair(deal=self.deal.model_copy(update={"locked_revision_id": "r3"}))
        with self.assertRaises(ValueError):
            schemas.ComparisonRevision.model_validate(self.revision.model_dump() | {"category": "camera"})

    def test_reject_wrong_deal_revision_stage_or_uploader_in_either_set(self):
        for key, records, opposite in (("presell", self.before, self.after), ("postsell", self.after, self.before)):
            for update in ({"deal_id": "other"}, {"revision_id": "r1"}, {"stage": opposite[0].stage},
                           {"uploader_id": opposite[0].uploader_id}, {"uploader_id": "outsider"}):
                with self.subTest(key=key, update=update), self.assertRaises(ValueError):
                    self.pair(**{key: (*records[1:], records[0].model_copy(update=update))})

    def test_reject_duplicate_angles_and_evidence_reuse_including_details(self):
        for key, records in (("presell", self.before), ("postsell", self.after)):
            for update in ({"angle": "back"}, {"evidence_id": records[1].evidence_id}):
                with self.subTest(key=key, update=update), self.assertRaises(ValueError):
                    self.pair(**{key: (records[0].model_copy(update=update), *records[1:])})
        for record in (self.after[0], self.photo("POSTSELL", None)):
            with self.assertRaises(ValueError):
                self.pair(postsell=(record.model_copy(update={"evidence_id": "photo-front"}),))

    def test_reject_replaced_relabelled_or_incomplete_presell_evidence(self):
        with self.assertRaises(ValueError):
            self.pair(presell=(*self.before[1:], self.before[0].model_copy(update={"evidence_id": "new"})))
        with self.assertRaises(ValueError):
            self.pair(presell=tuple(p.model_copy(update={"angle": a}) for p, a in zip(self.before, reversed(ANGLES))))
        with self.assertRaises(ValueError):
            self.pair(presell=self.before[:-1])
        with self.assertRaises(ValueError):
            incomplete = self.revision.model_copy(update={"photos": self.revision.photos[:-1]})
            self.pair(presell=self.before[:-1], revision=incomplete)

    def test_reject_defect_referencing_a_different_presell_photo(self):
        for update in ({"evidence_id": "delivery-right"}, {"angle": "front"}):
            finding = self.revision.known_defects[0].model_copy(update=update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.pair(revision=self.revision.model_copy(update={"known_defects": (finding,)}))
