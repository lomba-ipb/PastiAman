"""Plan, execute and summarize inspections from authorized evidence."""

import json
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from time import perf_counter_ns

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS, ShoeAngle
from integrations import gemini

from . import tools
from .schemas import (
    ComparisonAccess, ComparisonResult,
    DefectCloseupResult, InspectionExecutionRecord, InspectionFailure, InspectionPhoto, InspectionResult,
    InspectionStep, PairEligibility, PendingRetry, PhotoRejection, PhotoRetake, PostsellPairing, PostsellQuality,
    PostsellView, PresellCheckpoint, PresellPlan, PresellProgress, PresellSummary, StepExecutionResult,
    SummaryFailure, SummaryFinding, ViewSummary, VisualInspectionResult,
)

PriorResults = Mapping[str, InspectionResult | gemini.GeminiError]


def _validate_result(photo: InspectionPhoto, result: VisualInspectionResult | DefectCloseupResult) -> None:
    if photo.angle is not None and isinstance(result, VisualInspectionResult):
        sufficient = result.evidence_sufficient
        required = SHOE_REGIONS[photo.angle]
        if sorted(r.region for r in result.regions) != sorted(required):
            raise ValueError("Region assessments do not match the requested view")
        if sufficient and (
            result.function_name == "request_view" or result.observed_angle != photo.angle
            or result.missing_regions or result.partial_regions or result.unclear_regions
            or any(r.status != "VISIBLE" for r in result.regions)
        ):
            raise ValueError("Accepted view does not match the requested angle or coverage")
    elif photo.angle is None and isinstance(result, DefectCloseupResult):
        sufficient = result.detail_sufficient
        if sufficient and not result.detail_clear:
            raise ValueError("Accepted close-up must be clear")
    else:
        raise ValueError("Inspection result does not match photo kind")
    if sufficient != (result.retake_reason is None) or (not sufficient and result.defects):
        raise ValueError("Inconsistent retake result")
    if sufficient and not result.item_visible:
        raise ValueError("Accepted photo must show the item")


def plan_presell_inspection(
    category: str,
    photos: Iterable[InspectionPhoto],
    results: PriorResults,
) -> PresellPlan:
    """Use only active photos and tool outcomes for a single authorized revision."""
    guided = {}
    closeups = []
    ids = set()
    for photo in photos:
        if photo.evidence_id in ids:
            raise ValueError("Duplicate evidence ID")
        ids.add(photo.evidence_id)
        if photo.angle is None:
            closeups.append(photo)
        elif photo.angle in guided:
            raise ValueError("Multiple active photos for one angle")
        else:
            guided[photo.angle] = photo

    if results.keys() - ids:
        raise ValueError("Result references unknown evidence")
    coverage = tools.check_photo_coverage(category, guided)
    angles = REQUIRED_ANGLES[category]
    ordered = [guided[a] for a in angles if a in guided] + closeups
    sufficient = set()
    retakes = []
    failures = []
    defects = {}
    pending = None
    for photo in ordered:
        key = photo.evidence_id
        if key not in results:
            pending = pending or photo
            continue
        result = results[key]
        if isinstance(result, (InspectionFailure, gemini.GeminiError)):
            failures.append(key)
            continue
        if not isinstance(result, PhotoRejection):
            _validate_result(photo, result)
        if result.retake_reason:
            retakes.append(PhotoRetake(**photo.model_dump(), reason=result.retake_reason))
            continue
        if photo.angle is not None:
            sufficient.add(photo.angle)
        if result.defects:
            defects[key] = tuple(result.defects)

    target = None
    angle = None
    if failures:
        status, action = "FAILED", None
    elif pending:
        status = "IN_PROGRESS" if results else "PENDING"
        action = "INSPECT_VIEW" if pending.angle else "INSPECT_CLOSEUP"
        target, angle = pending.evidence_id, pending.angle
    elif len(sufficient) < coverage.required_count:
        status, action = "NEEDS_EVIDENCE", "REQUEST_VIEW"
        angle = next(a for a in angles if a not in sufficient)
        if angle in guided:
            target = guided[angle].evidence_id
    else:
        status, action = "READY_FOR_REVIEW", "READY_FOR_REVIEW"

    return PresellPlan(
        status=status, next_action=action, target_evidence_id=target, target_angle=angle,
        required_views=coverage.required_count,
        sufficient_views=len(sufficient),
        missing_angles=coverage.missing_angles,
        retakes=tuple(retakes),
        failed_evidence_ids=tuple(failures),
        defects_by_evidence=defects,
    )


def _provider_failure(error: gemini.GeminiError) -> InspectionFailure:
    if isinstance(error, gemini.GeminiUnavailable):
        return InspectionFailure(error_code="PROVIDER_UNAVAILABLE", retry_after=error.retry_after)
    if isinstance(error, gemini.GeminiConfigurationError):
        return InspectionFailure(error_code="PROVIDER_CONFIGURATION")
    if isinstance(error, gemini.InvalidGeminiResponse):
        return InspectionFailure(error_code="INVALID_PROVIDER_RESPONSE")
    return InspectionFailure(error_code="PROVIDER_ERROR")


def inspect_postsell_view(
    pairing: PostsellPairing, angle: ShoeAngle, load_image: Callable[[str], bytes],
) -> PostsellQuality | PostsellView | InspectionFailure:
    """Check one delivery view. The loader must recheck access before reading."""
    try:
        return tools.check_postsell_coverage(pairing, angle, load_image)
    except gemini.GeminiError as error:
        return _provider_failure(error)


def inspect_postsell_pair(
    pairing: PostsellPairing, angle: ShoeAngle, baseline: PresellProgress, load_image: Callable[[str], bytes],
) -> PairEligibility | InspectionFailure:
    """Use the locked presell checkpoint before reading one authorized buyer original."""
    pair = tools.get_photo_pair(pairing, angle)
    if (baseline.deal_id, baseline.revision_id) != (pairing.deal_id, pairing.revision_id):
        raise ValueError("Presell checkpoint outside the approved revision")
    expected = {(p.presell_id, p.angle) for p in pairing.pairs}
    expected.update((key, None) for key in pairing.presell_closeup_ids)
    if {(p.evidence_id, p.angle) for p in baseline.photos} != expected:
        raise ValueError("Presell checkpoint differs from the approved photos")
    summary = build_presell_summary(baseline)
    view = next(v for v in summary.views if v.angle == angle)
    delivery = None
    if pair.postsell_id is not None:
        result = baseline.results.get(pair.presell_id)
        if isinstance(result, InspectionFailure):
            return result
        if view.status == "SUFFICIENT":
            delivery = inspect_postsell_view(pairing, angle, load_image)
            if isinstance(delivery, InspectionFailure):
                return delivery
    return PairEligibility(
        deal_id=pairing.deal_id, revision_id=pairing.revision_id, pair=pair,
        baseline=view, known_defects=pairing.known_defects, delivery=delivery,
    )


def execute_postsell_comparison(
    eligibility: PairEligibility, *, authorize: Callable[[], ComparisonAccess | None],
    load_original: Callable[[ComparisonAccess, str], bytes],
) -> ComparisonResult | InspectionFailure:
    """Compare one previously checked pair for the current buyer."""
    access = authorize()
    if not isinstance(access, ComparisonAccess) or access.actor_id != access.deal.buyer_id:
        raise PermissionDenied

    def recheck_access():
        if authorize() != access:
            raise PermissionDenied

    pairing = tools.pair_postsell_photos(
        deal=access.deal, revision=access.revision, approvals=access.approvals,
        presell=access.presell, postsell=access.postsell,
    )
    pair = tools.require_comparable_pair(pairing, eligibility)
    originals = {}
    for key in (pair.presell_id, pair.postsell_id):
        if key == pair.postsell_id:
            recheck_access()
        data = tools.load_evidence_image(key, lambda evidence_id: load_original(access, evidence_id))
        if isinstance(data, InspectionFailure):
            return data
        originals[key] = data
    try:
        result = tools.compare_photo_pair(pairing, eligibility, originals, before_request=recheck_access)
    except tools.InvalidComparisonOriginal:
        return InspectionFailure(error_code="EVIDENCE_INVALID")
    except gemini.GeminiError as error:
        return _provider_failure(error)
    recheck_access()
    return result


def _inspect_target(category: str, plan: PresellPlan, load_image: Callable[[str], bytes]):
    data = tools.load_evidence_image(plan.target_evidence_id, load_image)
    if isinstance(data, InspectionFailure):
        return "load_image", data

    try:
        if plan.next_action == "INSPECT_VIEW":
            tool = "inspect_photo_view"
            return tool, tools.inspect_photo_view(category, plan.target_angle, data)
        tool = "inspect_defect_closeup"
        return tool, tools.inspect_defect_closeup(category, data)
    except tools.PhotoRejected as error:
        return tool, PhotoRejection(retake_reason=error.reason)
    except gemini.GeminiError as error:
        return tool, _provider_failure(error)


def execute_presell_step(
    category: str,
    photos: Iterable[InspectionPhoto],
    results: PriorResults,
    load_image: Callable[[str], bytes],
    *,
    now: datetime | None = None,
) -> StepExecutionResult:
    """Run at most one inspection. The loader must enforce actor and revision access."""
    photos = tuple(photos)
    updated = {
        key: _provider_failure(value) if isinstance(value, gemini.GeminiError) else value
        for key, value in results.items()
    }
    plan = plan_presell_inspection(category, photos, updated)
    if plan.next_action not in ("INSPECT_VIEW", "INSPECT_CLOSEUP"):
        return StepExecutionResult(step=None, results=updated, plan=plan)

    started_at = now or timezone.now()
    start = perf_counter_ns()
    tool, result = _inspect_target(category, plan, load_image)
    duration_ms = (perf_counter_ns() - start) // 1_000_000
    updated[plan.target_evidence_id] = result
    step = build_inspection_step(plan.target_evidence_id, plan.target_angle, tool, result, started_at, duration_ms)
    return StepExecutionResult(
        step=step, results=updated, plan=plan_presell_inspection(category, photos, updated),
    )


def build_inspection_step(evidence_id, angle, tool, result: InspectionResult, started_at, duration_ms) -> InspectionStep:
    if isinstance(result, InspectionFailure):
        outcome = "FAILED"
    elif result.retake_reason:
        outcome = "RETAKE_REQUIRED"
    else:
        outcome = "SUCCEEDED"
    return InspectionStep(
        action="INSPECT_VIEW" if angle else "INSPECT_CLOSEUP", tool=tool, evidence_id=evidence_id, angle=angle,
        function_name=(
            result.function_name if isinstance(result, (VisualInspectionResult, DefectCloseupResult)) else None
        ),
        started_at=started_at, duration_ms=duration_ms,
        outcome=outcome, defect_count=len(result.defects) if outcome == "SUCCEEDED" else 0,
        retake_reason=result.retake_reason if outcome == "RETAKE_REQUIRED" else None,
        error_code=result.error_code if outcome == "FAILED" else None,
    )


_ATTEMPT_LIMITS = {"PROVIDER_UNAVAILABLE": 3, "EVIDENCE_UNAVAILABLE": 3, "INVALID_PROVIDER_RESPONSE": 2}


def plan_presell_progress(progress: PresellProgress) -> PresellPlan:
    plan = plan_presell_inspection(progress.category, progress.photos, progress.results)
    retry = progress.retry
    if retry is None:
        return plan
    if not progress.steps or plan.failed_evidence_ids != (retry.evidence_id,):
        raise ValueError("Retry must target the failed photo")
    last = progress.steps[-1]
    failure = progress.results[retry.evidence_id]
    if (
        last.outcome != "FAILED" or last.error_code != retry.error_code
        or retry.failed_at < last.started_at
        or retry != _next_retry(progress.steps, failure, retry.failed_at)
    ):
        raise ValueError("Retry does not match inspection history")
    return plan.model_copy(update={
        "status": "RETRY_PENDING", "target_evidence_id": retry.evidence_id, "target_angle": last.angle,
    })


def _next_retry(
    steps: tuple[InspectionStep, ...], failure: InspectionFailure, now: datetime,
) -> PendingRetry | None:
    key = steps[-1].evidence_id
    attempts = sum(step.evidence_id == key for step in steps)
    limit = _ATTEMPT_LIMITS.get(failure.error_code, 1)
    if attempts >= limit:
        return None
    deadline = now + timedelta(seconds=(5, 20)[attempts - 1])
    hint = failure.retry_after
    if isinstance(hint, int):
        hint = now + timedelta(seconds=hint)
    return PendingRetry(
        evidence_id=key, attempts=attempts, max_attempts=limit,
        error_code=failure.error_code, failed_at=now, retry_at=max(deadline, hint or deadline),
    )


def can_resume_presell_inspection(progress: PresellProgress, now: datetime) -> bool:
    """Use the same eligibility rules when reserving and executing an attempt."""
    if timezone.is_naive(now):
        raise ValueError("An aware inspection time is required")
    plan = plan_presell_progress(progress)
    if progress.retry:
        return now >= progress.retry.retry_at
    return plan.next_action in ("INSPECT_VIEW", "INSPECT_CLOSEUP")


def resume_presell_inspection(
    progress: PresellProgress, load_image: Callable[[str], bytes], *, now: datetime | None = None,
    clock: Callable[[], datetime] = timezone.now,
) -> PresellProgress:
    """Advance one authorized checkpoint without sleeping or repeating completed work."""
    start = now or clock()
    if not can_resume_presell_inspection(progress, start):
        return progress
    photos, results = progress.photos, progress.results
    if progress.retry:
        # New evidence may precede the retry in capture order.
        photos = tuple(p for p in photos if p.evidence_id == progress.retry.evidence_id)
        results = {}
    run = execute_presell_step(progress.category, photos, results, load_image, now=start)
    steps = (*progress.steps, run.step)
    result = run.results[run.step.evidence_id]
    retry = _next_retry(steps, result, now or clock()) if isinstance(result, InspectionFailure) else None
    return progress.model_copy(update={
        "results": progress.results | run.results, "steps": steps, "retry": retry,
    })


def update_presell_evidence(
    progress: PresellProgress, photos: Iterable[InspectionPhoto], *,
    deal_id: str, previous_revision_id: str, revision_id: str,
) -> PresellProgress:
    """Apply a server-authorized successor revision with immutable evidence IDs."""
    if deal_id != progress.deal_id or previous_revision_id != progress.revision_id:
        raise ValueError("Unrelated deal or stale revision")
    if revision_id.strip() == previous_revision_id:
        raise ValueError("Evidence changes require a new revision")
    plan_presell_progress(progress)
    previous = {p.evidence_id: p for p in progress.photos}
    photos = tuple(photos)
    active = {p.evidence_id for p in photos}
    for photo in photos:
        key = photo.evidence_id
        if key in progress.retired_ids or (key in previous and photo != previous[key]):
            raise ValueError("A replacement must have a new evidence ID")
    revised = PresellProgress(
        deal_id=deal_id, revision_id=revision_id, category=progress.category, photos=photos,
        results={k: v for k, v in progress.results.items() if k in active},
        steps=progress.steps, retired_ids=progress.retired_ids.union(previous.keys() - active),
        retry=progress.retry if progress.retry and progress.retry.evidence_id in active else None,
    )
    plan_presell_progress(revised)
    return revised


def _validate_checkpoint(progress: PresellProgress) -> PresellPlan:
    plan = plan_presell_progress(progress)
    photos = {photo.evidence_id: photo for photo in progress.photos}
    if photos.keys() & progress.retired_ids:
        raise ValueError("Retired evidence cannot be active")
    latest = {}
    attempts = {}
    for index, step in enumerate(progress.steps):
        key = step.evidence_id
        if key in latest:
            previous = latest[key]
            if (
                previous != progress.steps[index - 1] or previous.outcome != "FAILED"
                or previous.angle != step.angle or attempts[key] >= _ATTEMPT_LIMITS.get(previous.error_code, 1)
            ):
                raise ValueError("Only retryable attempts can repeat an inspection")
        attempts[key] = attempts.get(key, 0) + 1
        latest[key] = step
        if key not in progress.retired_ids and (key not in progress.results or step.angle != photos[key].angle):
            raise ValueError("Step references missing or inconsistent evidence")

    for key, step in latest.items():
        if key in progress.retired_ids:
            continue
        result = progress.results[key]
        tool = "inspect_photo_view" if step.angle else "inspect_defect_closeup"
        if isinstance(result, InspectionFailure):
            if result.error_code in ("EVIDENCE_MISSING", "EVIDENCE_UNAVAILABLE"):
                tool = "load_image"
            if step != progress.steps[-1] or (
                progress.retry is None and _next_retry(progress.steps, result, step.started_at)
            ):
                raise ValueError("Failure does not match retry history")
        if step != build_inspection_step(key, step.angle, tool, result, step.started_at, step.duration_ms):
            raise ValueError("Step does not match its inspection result")
    return plan


def serialize_checkpoint(progress: PresellProgress) -> dict:
    """Return a versioned JSON object for server-side storage."""
    _validate_checkpoint(progress)
    return PresellCheckpoint(schema_version=1, progress=progress).model_dump(mode="json")


def restore_checkpoint(data: dict) -> PresellProgress:
    """Parse a server-owned JSON object and recheck evidence and retry invariants."""
    progress = PresellCheckpoint.model_validate_json(json.dumps(data)).progress
    _validate_checkpoint(progress)
    return progress


def build_execution_record(
    previous_progress: PresellProgress, updated_progress: PresellProgress,
) -> InspectionExecutionRecord | None:
    """Snapshot one resume call before a retry or replacement can supersede its result."""
    before, after = previous_progress, updated_progress
    plan = _validate_checkpoint(before)
    if before == after:
        return None
    _validate_checkpoint(after)
    if len(after.steps) != len(before.steps) + 1:
        raise ValueError("Expected one new inspection step")
    step = after.steps[-1]
    key = step.evidence_id
    if key != plan.target_evidence_id or key not in after.results:
        raise ValueError("Step must inspect the planned evidence")
    if before.retry:
        if step.started_at < before.retry.retry_at:
            raise ValueError("Inspection preceded its retry deadline")
    elif step.action != plan.next_action:
        raise ValueError("Step is not the next eligible inspection")
    result = after.results[key]
    expected = before.model_copy(update={
        "steps": (*before.steps, step), "results": before.results | {key: result}, "retry": after.retry,
    })
    if after != expected:
        raise ValueError("An inspection attempt cannot change revision, evidence or prior history")
    return InspectionExecutionRecord(
        schema_version=1, deal_id=after.deal_id, revision_id=after.revision_id,
        sequence=len(after.steps), step=step, result=result.model_copy(deep=True),
    )


def build_presell_summary(progress: PresellProgress) -> PresellSummary:
    """Summarize one authorized revision using only its current validated results."""
    plan = _validate_checkpoint(progress)
    photos = {p.evidence_id: p for p in progress.photos}

    guided = {}
    closeups = []
    for key, photo in photos.items():
        result = progress.results.get(key)
        reason = None
        if result is None:
            status = "PENDING"
        elif isinstance(result, InspectionFailure):
            status = "RETRY_PENDING" if progress.retry else "FAILED"
        else:
            reason = result.retake_reason
            status = "RETAKE_REQUIRED" if reason else "SUFFICIENT"
        visual = result if isinstance(result, VisualInspectionResult) else None
        view = ViewSummary(
            angle=photo.angle, evidence_id=key, status=status, retake_reason=reason,
            finding_count=len(plan.defects_by_evidence.get(key, ())),
            missing_regions=tuple(visual.missing_regions) if visual else (),
            partial_regions=tuple(visual.partial_regions) if visual else (),
            unclear_regions=tuple(visual.unclear_regions) if visual else (),
        )
        if photo.angle is None:
            closeups.append(view)
        else:
            guided[photo.angle] = view

    for angle in plan.missing_angles:
        guided[angle] = ViewSummary(angle=angle, evidence_id=None, status="MISSING")
    return PresellSummary(
        deal_id=progress.deal_id, revision_id=progress.revision_id, category=progress.category,
        status=plan.status, required_views=plan.required_views, sufficient_views=plan.sufficient_views,
        missing_angles=plan.missing_angles, retakes=plan.retakes, retry=progress.retry,
        views=tuple(guided[a] for a in REQUIRED_ANGLES[progress.category]), closeups=tuple(closeups),
        findings=tuple(
            SummaryFinding(**photos[key].model_dump(), **defect.model_dump())
            for key, defects in plan.defects_by_evidence.items() for defect in defects
        ),
        failures=() if progress.retry else tuple(
            SummaryFailure(**photos[key].model_dump(), error_code=progress.results[key].error_code)
            for key in plan.failed_evidence_ids
        ),
    )
