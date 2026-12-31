"""Local fixtures only. No participant, storage or provider access."""

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS

from .agent import build_presell_summary, resume_presell_inspection
from .presentation import VIEW_LABELS, build_activity_timeline
from .schemas import DefectCloseupResult, DefectObservation, InspectionPhoto, PresellProgress, VisualInspectionResult

SCENARIOS = {
    "empty": "Belum ada foto", "pending": "Menunggu pemeriksaan", "progress": "Sedang diperiksa",
    "damage": "Ada kerusakan", "retake": "Perlu foto ulang", "retry": "Menunggu percobaan ulang",
    "failed": "Pemeriksaan gagal", "ready": "Siap ditinjau",
}
_LABELS = {
    "MISSING": "Belum diunggah", "PENDING": "Menunggu", "SUFFICIENT": "Sesuai",
    "RETAKE_REQUIRED": "Foto ulang", "RETRY_PENDING": "Tertunda", "FAILED": "Gagal", "FINDING": "Ada temuan",
}


def _view(angle, blurry, stained):
    return VisualInspectionResult(
        item_visible=True, observed_angle=angle, observation="Sepatu kanvas biru.",
        regions=[{"region": r, "status": "VISIBLE"} for r in SHOE_REGIONS[angle]],
        evidence_sufficient=not blurry, retake_reason="POSSIBLE_BLUR" if blurry else None,
        missing_regions=[], partial_regions=[], unclear_regions=[],
        defects=[DefectObservation(type="STAIN", location="Sol", description="Noda pada sol.", visibility="CLEAR")]
        if stained else [],
    )


def preview_context(scenario):
    damaged = scenario in ("damage", "retake")
    angles = REQUIRED_ANGLES["shoes"] if scenario != "empty" else ()
    photos = [InspectionPhoto(evidence_id=a, kind="GUIDED", angle=a) for a in angles]
    completed = {"pending": 0, "progress": 3, "retry": 5, "failed": 5}.get(scenario, len(angles))
    results = {
        a: _view(a, scenario == "retake" and a == "top", damaged and a == "right")
        for a in angles[:completed]
    }
    if damaged:
        photos.append(InspectionPhoto(evidence_id="detail", kind="CLOSEUP"))
        results["detail"] = DefectCloseupResult(
            item_visible=True, detail_clear=True, detail_sufficient=True, retake_reason=None,
            observation="Sobekan pada sisi kanan", defects=[DefectObservation(
                type="TEAR", location="Sisi kanan", description="Kanvas sobek di dekat sol.", visibility="CLEAR",
            )],
        )
    progress = PresellProgress(deal_id="demo", revision_id="demo", photos=tuple(photos), results=results)
    if scenario in ("retry", "failed"):
        def unavailable(_key):
            if scenario == "retry":
                raise OSError
            raise FileNotFoundError

        progress = resume_presell_inspection(progress, unavailable)
    summary = build_presell_summary(progress)
    tiles = []
    for view in summary.views:
        state = "FINDING" if view.finding_count else view.status
        tiles.append((view.angle, VIEW_LABELS[view.angle].capitalize(), state, _LABELS[state]))
    return {
        "scenarios": SCENARIOS, "scenario": scenario, "photo": "damaged" if damaged else "intact",
        "timeline": build_activity_timeline(progress, ()), "tiles": tiles, "retakes": len(summary.retakes),
        "detail": results["detail"].observation if summary.closeups else None,
    }
