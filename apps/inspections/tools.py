from collections.abc import Iterable

from PIL import Image
from pydantic import ValidationError

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS
from integrations import gemini

from . import prompts, quality
from .schemas import CoverageResult, ImageQualityResult, RetakeReason, ShoeViewReport, VisualInspectionResult


def check_photo_coverage(category: str, angles: Iterable[str]) -> CoverageResult:
    """Check declared angles only. Photo content and quality are assessed separately."""
    required = REQUIRED_ANGLES.get(category)
    if required is None:
        raise ValueError("Unsupported item category")

    covered = set()
    for angle in angles:
        if angle not in required:
            raise ValueError("Invalid photo angle for this category")
        covered.add(angle)

    missing = tuple(angle for angle in required if angle not in covered)
    return CoverageResult(
        is_complete=not missing,
        required_count=len(required),
        covered_count=len(covered),
        missing_angles=missing,
    )


def check_image_quality(image_bytes: bytes) -> ImageQualityResult:
    """Check a single photo without changing the original evidence."""
    if len(image_bytes) > quality.MAX_FILE_BYTES:
        return ImageQualityResult.rejected("IMAGE_TOO_LARGE")

    try:
        image = quality.decode_photo(image_bytes)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        return ImageQualityResult.rejected("IMAGE_TOO_LARGE")
    except (OSError, ValueError, SyntaxError):
        return ImageQualityResult.rejected("INVALID_IMAGE")

    with image:
        width, height = image.size
        brightness, sharpness = quality.measure_photo(image)

    too_small = min(width, height) < quality.MIN_SHORT_SIDE
    issues = ["LOW_RESOLUTION"] if too_small else []
    if brightness < quality.MIN_BRIGHTNESS:
        issues.append("TOO_DARK")
    elif brightness > quality.MAX_BRIGHTNESS:
        issues.append("TOO_BRIGHT")
    if sharpness < quality.MIN_SHARPNESS:
        issues.append("POSSIBLE_BLUR")

    return ImageQualityResult(
        is_usable=not too_small,
        needs_review=not too_small and bool(issues),
        width=width,
        height=height,
        brightness=brightness,
        sharpness=sharpness,
        issues=tuple(issues),
    )


def _view_retake_reason(
    report: ShoeViewReport, expected_angle: str, *, incomplete: bool, unclear: bool
) -> RetakeReason | None:
    if not report.item_visible:
        return "ITEM_NOT_VISIBLE"

    observed = report.observed_angle
    # A crop can hide the toe that distinguishes left from right.
    opposite_side = {observed, expected_angle} == {"left", "right"}
    if incomplete and (observed in (expected_angle, "unknown") or opposite_side):
        return "INCOMPLETE_VIEW"
    if observed == "unknown":
        return "UNKNOWN_ANGLE"
    if observed != expected_angle:
        return "WRONG_ANGLE"
    if unclear:
        return "UNCLEAR_VIEW"
    return None


def inspect_photo_view(category: str, expected_angle: str, image_bytes: bytes) -> VisualInspectionResult:
    """Check the requested view and visible defects in one authorized presell photo."""
    if category != "shoes" or expected_angle not in SHOE_REGIONS:
        raise ValueError("Unsupported category or photo angle")
    image_quality = check_image_quality(image_bytes)
    if not image_quality.is_usable:
        raise ValueError("Photo requires replacement")

    # The quality check has verified the input is a still JPEG or PNG.
    mime_type = "image/jpeg" if image_bytes.startswith(b"\xff\xd8") else "image/png"
    required = SHOE_REGIONS[expected_angle]
    instruction = prompts.SHOE_VIEW.format(angle=expected_angle, regions=", ".join(required))
    raw = gemini.request_image_json(image_bytes, mime_type, instruction, ShoeViewReport.model_json_schema())
    try:
        report = ShoeViewReport.model_validate_json(raw)
    except ValidationError:
        raise gemini.InvalidGeminiResponse("Invalid photo inspection output") from None

    statuses = {entry.region: entry.status for entry in report.regions}
    if len(statuses) != len(report.regions) or statuses.keys() != set(required):
        raise gemini.InvalidGeminiResponse("Expected exactly one assessment per required region")

    missing = [name for name in required if statuses[name] == "MISSING"]
    partial = [name for name in required if statuses[name] == "PARTIAL"]
    unclear = [name for name in required if statuses[name] == "UNCLEAR"]
    if not report.item_visible and (report.observed_angle != "unknown" or len(missing) != len(required)):
        raise gemini.InvalidGeminiResponse("Inconsistent observations for an absent shoe")

    reason = _view_retake_reason(
        report, expected_angle, incomplete=bool(missing or partial), unclear=bool(unclear)
    )
    if report.defects and reason:
        raise gemini.InvalidGeminiResponse("Defects reported without sufficient evidence")

    observations = report.model_dump()
    if reason is None and "POSSIBLE_BLUR" in image_quality.issues:
        reason = "POSSIBLE_BLUR"
        observations["defects"] = []

    return VisualInspectionResult(
        **observations,
        evidence_sufficient=reason is None,
        retake_reason=reason,
        missing_regions=missing,
        partial_regions=partial,
        unclear_regions=unclear,
    )
