from collections.abc import Iterable

from apps.evidence.angles import REQUIRED_ANGLES

from .schemas import CoverageResult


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
