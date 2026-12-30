"""Plan one presell action from authorized evidence without loading images."""

from collections.abc import Iterable, Mapping

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS
from integrations.gemini import GeminiError

from .schemas import DefectCloseupResult, InspectionPhoto, PhotoRetake, PresellPlan, VisualInspectionResult
from .tools import check_photo_coverage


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
    results: Mapping[str, VisualInspectionResult | DefectCloseupResult | GeminiError],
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
    coverage = check_photo_coverage(category, guided)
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
        if isinstance(result, GeminiError):
            failures.append(key)
            continue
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
