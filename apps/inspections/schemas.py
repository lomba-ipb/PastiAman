from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from apps.evidence.angles import ShoeAngle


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


class VisualInspectionResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True, frozen=True)

    item_visible: bool
    observed_angle: Literal[ShoeAngle, "unknown"]
    evidence_sufficient: bool
    observation: str = Field(min_length=1, max_length=500)
