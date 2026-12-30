from dataclasses import dataclass


@dataclass(frozen=True)
class CoverageResult:
    is_complete: bool
    required_count: int
    covered_count: int
    missing_angles: tuple[str, ...]


@dataclass(frozen=True)
class ImageQualityResult:
    is_usable: bool
    needs_review: bool
    width: int | None
    height: int | None
    brightness: float | None
    sharpness: float | None
    issues: tuple[str, ...]

    @classmethod
    def rejected(cls, issue: str) -> "ImageQualityResult":
        return cls(False, False, None, None, None, None, (issue,))
