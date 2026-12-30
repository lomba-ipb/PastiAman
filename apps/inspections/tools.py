from collections.abc import Iterable

from PIL import Image

from apps.evidence.angles import REQUIRED_ANGLES

from . import quality
from .schemas import CoverageResult, ImageQualityResult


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
