"""Local fixtures only. No participant, storage or provider access."""

from datetime import UTC, datetime, timedelta

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS

from .agent import build_execution_record, build_inspection_step, build_presell_summary, resume_presell_inspection
from .presentation import VIEW_LABELS, build_activity_timeline
from .schemas import DefectCloseupResult, DefectObservation, InspectionPhoto, PresellProgress, VisualInspectionResult

SCENARIOS = {
    "empty": "Belum ada foto", "pending": "Menunggu pemeriksaan", "progress": "Sedang diperiksa",
    "damage": "Ada kerusakan", "retake": "Perlu foto ulang", "retry": "Menunggu percobaan ulang",
    "recovered": "Berhasil setelah dicoba ulang", "failed": "Pemeriksaan gagal",
    "uncertain": "Temuan belum pasti", "ready": "Siap ditinjau",
}
PLAYABLE = {"ready", "damage", "retake", "uncertain", "recovered", "failed"}
_INTERVAL = timedelta(seconds=3)
_LABELS = {
    "MISSING": "Belum diunggah", "PENDING": "Menunggu", "SUFFICIENT": "Sesuai",
    "RETAKE_REQUIRED": "Foto ulang", "RETRY_PENDING": "Tertunda", "FAILED": "Gagal", "FINDING": "Ada temuan",
}


def _view(angle, scenario):
    blurry = scenario == "retake" and angle == "top"
    defects = []
    if angle == "right" and scenario in ("damage", "retake", "uncertain"):
        defects.append(DefectObservation(
            type="STAIN", location="Sol", description="Noda pada sol.",
            visibility="UNCERTAIN" if scenario == "uncertain" else "CLEAR",
        ))
    return VisualInspectionResult(
        item_visible=True, observed_angle=angle, observation="Sepatu kanvas biru.",
        regions=[{"region": r, "status": "VISIBLE"} for r in SHOE_REGIONS[angle]],
        evidence_sufficient=not blurry, retake_reason="POSSIBLE_BLUR" if blurry else None,
        missing_regions=[], partial_regions=[], unclear_regions=[],
        defects=defects, function_name="record_view_observations",
    )


def _history(photos, results, scenario, limit):
    """Replay fixture outcomes with a fixed clock and the agent's actual retry policy."""
    def unavailable(_key):
        if scenario == "failed":
            raise FileNotFoundError
        raise OSError

    now = datetime(2026, 1, 1, 3, 32, 1, tzinfo=UTC)
    progress = PresellProgress(deal_id="demo", revision_id="demo", photos=tuple(photos))
    records = []
    for photo in photos:
        if len(records) == limit:
            break
        key = photo.evidence_id
        if photo.angle == "sole" and scenario in ("retry", "failed", "recovered"):
            failed = resume_presell_inspection(progress, unavailable, now=now)
            records.append(build_execution_record(progress, failed))
            progress = failed
            if scenario != "recovered" or len(records) == limit:
                break
            now = progress.retry.retry_at
        if key not in results:
            break
        tool = "inspect_photo_view" if photo.angle else "inspect_defect_closeup"
        step = build_inspection_step(key, photo.angle, tool, results[key], now, duration_ms=1200)
        after = progress.model_copy(update={
            "steps": (*progress.steps, step), "results": progress.results | {key: results[key]}, "retry": None,
        })
        records.append(build_execution_record(progress, after))
        progress = after
        now += _INTERVAL
    return progress, records


def preview_context(scenario, *, step=None):
    damaged = scenario in ("damage", "retake", "uncertain")
    angles = REQUIRED_ANGLES["shoes"] if scenario != "empty" else ()
    photos = [InspectionPhoto(evidence_id=a, kind="GUIDED", angle=a) for a in angles]
    completed = {"pending": 0, "progress": 3, "retry": 5, "failed": 5}.get(scenario, len(angles))
    results = {a: _view(a, scenario) for a in angles[:completed]}
    if scenario in ("damage", "retake"):
        photos.append(InspectionPhoto(evidence_id="detail", kind="CLOSEUP"))
        results["detail"] = DefectCloseupResult(
            item_visible=True, detail_clear=True, detail_sufficient=True, retake_reason=None,
            function_name="record_closeup_observations",
            observation="Sobekan pada sisi kanan", defects=[DefectObservation(
                type="TEAR", location="Sisi kanan", description="Kanvas sobek di dekat sol.", visibility="CLEAR",
            )],
        )
    progress, records = _history(photos, results, scenario, step)
    if step is not None and step != len(records):
        return None
    summary = build_presell_summary(progress)
    delay = None
    current_photo = None
    if step is not None and summary.retry:
        retry = summary.retry
        delay = int((retry.retry_at - retry.failed_at).total_seconds())
    elif step is not None and summary.status in {"PENDING", "IN_PROGRESS"}:
        current = next(view for view in (*summary.views, *summary.closeups) if view.status == "PENDING")
        current_photo = VIEW_LABELS[current.angle] if current.angle else "detail"
        delay = int(_INTERVAL.total_seconds())
    tiles = []
    for view in summary.views:
        state = "FINDING" if view.finding_count else view.status
        tiles.append((view.angle, VIEW_LABELS[view.angle].capitalize(), state, _LABELS[state]))
    return {
        "scenarios": SCENARIOS, "scenario": scenario, "photo": "damaged" if damaged else "intact",
        "timeline": build_activity_timeline(progress, records), "tiles": tiles, "retakes": len(summary.retakes),
        "detail": results["detail"].observation if "detail" in progress.results else None,
        "playable": scenario in PLAYABLE, "step": step, "delay": delay,
        "next_step": step + 1 if delay else 0, "current_photo": current_photo,
    }
