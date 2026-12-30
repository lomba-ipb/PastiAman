from collections.abc import Iterable

from PIL import Image
from pydantic import ValidationError

from apps.evidence.angles import REQUIRED_ANGLES
from integrations import gemini

from . import prompts, quality
from .schemas import CoverageResult, ImageQualityResult, VisualInspectionResult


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


def inspect_photo_view(category: str, expected_angle: str, image_bytes: bytes) -> VisualInspectionResult:
    """Check the requested view and visible defects in one authorized presell photo."""
    if category != "shoes" or expected_angle not in REQUIRED_ANGLES[category]:
        raise ValueError("Unsupported category or photo angle")
    if not check_image_quality(image_bytes).is_usable:
        raise ValueError("Photo requires replacement")

    # The quality check has verified the input is a still JPEG or PNG.
    mime_type = "image/jpeg" if image_bytes.startswith(b"\xff\xd8") else "image/png"
    raw = gemini.request_image_json(
        image_bytes, mime_type, prompts.SHOE_VIEW.format(angle=expected_angle),
        VisualInspectionResult.model_json_schema(),
    )
    try:
        result = VisualInspectionResult.model_validate_json(raw)
    except ValidationError:
        raise gemini.InvalidGeminiResponse("Invalid photo inspection output") from None

    if not result.item_visible and result.observed_angle != "unknown":
        raise gemini.InvalidGeminiResponse("Angle reported for an absent item")
    if result.evidence_sufficient and result.observed_angle != expected_angle:
        raise gemini.InvalidGeminiResponse("Requested angle was not established")
    if result.defects and not result.evidence_sufficient:
        raise gemini.InvalidGeminiResponse("Defects reported without sufficient evidence")
    return result
