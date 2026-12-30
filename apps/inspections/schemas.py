from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from apps.evidence.angles import ShoeAngle, ShoeRegion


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


class _InspectionOutput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True, frozen=True)


class DefectObservation(_InspectionOutput):
    """A visible indication in one presell photo, pending human review."""

    type: Literal["SCRATCH", "SCUFF", "STAIN", "TEAR", "SOLE_WEAR", "SEPARATION", "OTHER"]
    location: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=300)
    visibility: Literal["CLEAR", "UNCERTAIN"]


class RegionAssessment(_InspectionOutput):
    region: ShoeRegion
    status: Literal["VISIBLE", "PARTIAL", "MISSING", "UNCLEAR"]


class ShoeViewReport(_InspectionOutput):
    """Only observations may come from Gemini."""

    item_visible: bool
    observed_angle: Literal[ShoeAngle, "unknown"]
    regions: list[RegionAssessment] = Field(min_length=2, max_length=4)
    observation: str = Field(min_length=1, max_length=500)
    defects: list[DefectObservation] = Field(max_length=5)


RetakeReason = Literal[
    "ITEM_NOT_VISIBLE", "UNKNOWN_ANGLE", "WRONG_ANGLE", "INCOMPLETE_VIEW", "UNCLEAR_VIEW",
    "POSSIBLE_BLUR",
]


class VisualInspectionResult(ShoeViewReport):
    """Django's assessment of the requested view."""

    evidence_sufficient: bool
    retake_reason: RetakeReason | None
    missing_regions: list[ShoeRegion]
    partial_regions: list[ShoeRegion]
    unclear_regions: list[ShoeRegion]


class DefectCloseupReport(_InspectionOutput):
    item_visible: bool
    detail_clear: bool
    observation: str = Field(min_length=1, max_length=500)
    defects: list[DefectObservation] = Field(max_length=5)


class DefectCloseupResult(DefectCloseupReport):
    """Sufficiency applies only to the photographed detail."""

    detail_sufficient: bool
    retake_reason: Literal["ITEM_NOT_VISIBLE", "UNCLEAR_VIEW", "POSSIBLE_BLUR"] | None


class InspectionPhoto(BaseModel, strict=True, frozen=True, extra="forbid", str_strip_whitespace=True):
    evidence_id: str = Field(min_length=1)
    kind: Literal["GUIDED", "CLOSEUP"]
    angle: ShoeAngle | None = None

    @model_validator(mode="after")
    def validate_angle(self):
        if (self.kind == "GUIDED") != (self.angle is not None):
            raise ValueError("Only guided photos require an angle")
        return self


class PhotoRetake(InspectionPhoto):
    reason: RetakeReason


class PresellPlan(_InspectionOutput):
    status: Literal["PENDING", "IN_PROGRESS", "NEEDS_EVIDENCE", "READY_FOR_REVIEW", "FAILED"]
    next_action: Literal["INSPECT_VIEW", "INSPECT_CLOSEUP", "REQUEST_VIEW", "READY_FOR_REVIEW"] | None
    target_evidence_id: str | None = None
    target_angle: ShoeAngle | None = None
    required_views: int
    sufficient_views: int
    missing_angles: tuple[ShoeAngle, ...]
    retakes: tuple[PhotoRetake, ...]
    failed_evidence_ids: tuple[str, ...]
    defects_by_evidence: dict[str, tuple[DefectObservation, ...]]

    @computed_field
    @property
    def defect_count(self) -> int:
        return sum(len(defects) for defects in self.defects_by_evidence.values())
