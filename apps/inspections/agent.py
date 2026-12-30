"""Plan or execute one presell action from authorized evidence."""

from collections.abc import Callable, Iterable, Mapping
from time import perf_counter_ns

from django.core.exceptions import PermissionDenied
from django.utils import timezone

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS
from integrations import gemini

from . import tools
from .schemas import (
    DefectCloseupResult, InspectionFailure, InspectionPhoto, InspectionResult, InspectionStep,
    PhotoRejection, PhotoRetake, PresellPlan, StepExecutionResult, VisualInspectionResult,
)

PriorResults = Mapping[str, InspectionResult | gemini.GeminiError]


def _validate_result(photo: InspectionPhoto, result: VisualInspectionResult | DefectCloseupResult) -> None:
    if photo.angle is not None and isinstance(result, VisualInspectionResult):
        sufficient = result.evidence_sufficient
        required = SHOE_REGIONS[photo.angle]
        if sorted(r.region for r in result.regions) != sorted(required):
            raise ValueError("Region assessments do not match the requested view")
        if sufficient and (
            result.observed_angle != photo.angle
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
        return InspectionFailure(error_code="PROVIDER_UNAVAILABLE")
    if isinstance(error, gemini.GeminiConfigurationError):
        return InspectionFailure(error_code="PROVIDER_CONFIGURATION")
    if isinstance(error, gemini.InvalidGeminiResponse):
        return InspectionFailure(error_code="INVALID_PROVIDER_RESPONSE")
    return InspectionFailure(error_code="PROVIDER_ERROR")


def _inspect_target(category: str, plan: PresellPlan, load_image: Callable[[str], bytes]):
    try:
        data = load_image(plan.target_evidence_id)
    except (PermissionDenied, PermissionError):
        raise PermissionDenied from None
    except (OSError, KeyError):
        data = None
    if not isinstance(data, bytes):
        return "load_image", InspectionFailure(error_code="EVIDENCE_UNAVAILABLE")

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

    started_at = timezone.now()
    start = perf_counter_ns()
    tool, result = _inspect_target(category, plan, load_image)
    duration_ms = (perf_counter_ns() - start) // 1_000_000
    updated[plan.target_evidence_id] = result
    if isinstance(result, InspectionFailure):
        outcome = "FAILED"
    elif result.retake_reason:
        outcome = "RETAKE_REQUIRED"
    else:
        outcome = "SUCCEEDED"
    step = InspectionStep(
        action=plan.next_action, tool=tool, evidence_id=plan.target_evidence_id, angle=plan.target_angle,
        started_at=started_at, duration_ms=duration_ms,
        outcome=outcome, defect_count=len(result.defects) if outcome == "SUCCEEDED" else 0,
        retake_reason=result.retake_reason if outcome == "RETAKE_REQUIRED" else None,
        error_code=result.error_code if outcome == "FAILED" else None,
    )
    return StepExecutionResult(
        step=step, results=updated, plan=plan_presell_inspection(category, photos, updated),
    )
