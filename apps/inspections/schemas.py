from dataclasses import dataclass
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, computed_field, model_validator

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


DefectType = Literal["SCRATCH", "SCUFF", "STAIN", "TEAR", "SOLE_WEAR", "SEPARATION", "OTHER"]


class DefectObservation(_InspectionOutput):
    """A visible indication in one presell photo, pending human review."""

    type: DefectType
    location: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=300)
    visibility: Literal["CLEAR", "UNCERTAIN"]


class RegionAssessment(_InspectionOutput):
    region: ShoeRegion
    status: Literal["VISIBLE", "PARTIAL", "MISSING", "UNCLEAR"]


class ShoeCoverageReport(_InspectionOutput):
    """Only visibility, angle and region observations for a delivery photo."""

    item_visible: bool
    observed_angle: Literal[ShoeAngle, "unknown"]
    regions: list[RegionAssessment] = Field(min_length=2, max_length=4)


class ShoeViewReport(ShoeCoverageReport):
    observation: str = Field(min_length=1, max_length=500)
    defects: list[DefectObservation] = Field(max_length=5)


RetakeReason = Literal[
    "ITEM_NOT_VISIBLE", "UNKNOWN_ANGLE", "WRONG_ANGLE", "INCOMPLETE_VIEW", "UNCLEAR_VIEW",
    "POSSIBLE_BLUR",
]

InspectionFunction = Literal["record_view_observations", "record_closeup_observations", "request_view"]


class VisualInspectionResult(ShoeViewReport):
    """Django's assessment of the requested view."""

    evidence_sufficient: bool
    function_name: Literal["record_view_observations", "request_view"] | None = None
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
    function_name: Literal["record_closeup_observations", "request_view"] | None = None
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


LocalRejectionReason = Literal["INVALID_IMAGE", "IMAGE_TOO_LARGE", "LOW_RESOLUTION"]
FailureCode = Literal[
    "EVIDENCE_UNAVAILABLE", "PROVIDER_UNAVAILABLE", "PROVIDER_CONFIGURATION",
    "INVALID_PROVIDER_RESPONSE", "PROVIDER_ERROR", "EVIDENCE_MISSING", "EVIDENCE_INVALID",
]


class PhotoRejection(_InspectionOutput):
    retake_reason: LocalRejectionReason


class InspectionFailure(_InspectionOutput):
    error_code: FailureCode
    retry_after: int | AwareDatetime | None = None


InspectionResult = VisualInspectionResult | DefectCloseupResult | PhotoRejection | InspectionFailure


class PhotoRetake(InspectionPhoto):
    reason: RetakeReason | LocalRejectionReason


PresellStatus = Literal["PENDING", "IN_PROGRESS", "RETRY_PENDING", "NEEDS_EVIDENCE", "READY_FOR_REVIEW", "FAILED"]
StepOutcome = Literal["SUCCEEDED", "RETAKE_REQUIRED", "FAILED"]


class PresellPlan(_InspectionOutput):
    status: PresellStatus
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


class InspectionStep(_InspectionOutput):
    action: Literal["INSPECT_VIEW", "INSPECT_CLOSEUP"]
    tool: Literal["load_image", "inspect_photo_view", "inspect_defect_closeup"]
    function_name: InspectionFunction | None = None
    evidence_id: str
    angle: ShoeAngle | None
    started_at: AwareDatetime
    duration_ms: int = Field(ge=0)
    outcome: StepOutcome
    defect_count: int = Field(ge=0)
    retake_reason: RetakeReason | LocalRejectionReason | None = None
    error_code: FailureCode | None = None


class StepExecutionResult(_InspectionOutput):
    step: InspectionStep | None
    results: dict[str, InspectionResult]
    plan: PresellPlan


class PendingRetry(_InspectionOutput):
    evidence_id: str
    attempts: int = Field(ge=1, le=2)
    max_attempts: int = Field(ge=2, le=3)
    error_code: FailureCode
    failed_at: AwareDatetime
    retry_at: AwareDatetime


class PresellProgress(_InspectionOutput):
    """Server-owned checkpoint. Derive coverage from active results after restoring."""

    deal_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    category: Literal["shoes"] = "shoes"
    photos: tuple[InspectionPhoto, ...]
    results: dict[str, InspectionResult] = Field(default_factory=dict)
    steps: tuple[InspectionStep, ...] = ()
    retry: PendingRetry | None = None
    retired_ids: frozenset[str] = frozenset()


class PresellCheckpoint(_InspectionOutput):
    schema_version: int = Field(ge=1, le=1)
    progress: PresellProgress


class InspectionExecutionRecord(_InspectionOutput):
    schema_version: int = Field(ge=1, le=1)
    deal_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    sequence: int = Field(ge=1)
    step: InspectionStep
    result: InspectionResult


class ViewSummary(_InspectionOutput):
    angle: ShoeAngle | None
    evidence_id: str | None
    status: Literal["MISSING", "PENDING", "SUFFICIENT", "RETAKE_REQUIRED", "RETRY_PENDING", "FAILED"]
    retake_reason: RetakeReason | LocalRejectionReason | None = None
    finding_count: int = 0
    missing_regions: tuple[ShoeRegion, ...] = ()
    partial_regions: tuple[ShoeRegion, ...] = ()
    unclear_regions: tuple[ShoeRegion, ...] = ()


class SummaryFinding(InspectionPhoto, DefectObservation):
    """One observation from one active photo. Multiple photos can show the same defect."""


class ComparisonDeal(_InspectionOutput):
    deal_id: str = Field(min_length=1)
    locked_revision_id: str = Field(min_length=1)
    seller_id: str = Field(min_length=1)
    buyer_id: str = Field(min_length=1)


class _RevisionRef(_InspectionOutput):
    deal_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)


class ComparisonRevision(_RevisionRef):
    category: Literal["shoes"]
    locked: bool
    photos: tuple[InspectionPhoto, ...]
    known_defects: tuple[SummaryFinding, ...] = ()


class RevisionApproval(_RevisionRef):
    user_id: str = Field(min_length=1)
    approved: bool


class ComparisonEvidence(InspectionPhoto, _RevisionRef):
    stage: Literal["PRESELL", "POSTSELL"]
    uploader_id: str = Field(min_length=1)


@dataclass(frozen=True)
class ComparisonAccess:
    """Current server records for an actor authorized to inspect a delivered deal."""

    actor_id: str
    deal: ComparisonDeal
    revision: ComparisonRevision
    approvals: tuple[RevisionApproval, ...]
    presell: tuple[ComparisonEvidence, ...]
    postsell: tuple[ComparisonEvidence, ...]


class PhotoPair(_InspectionOutput):
    angle: ShoeAngle
    presell_id: str = Field(min_length=1)
    postsell_id: str | None = Field(min_length=1)

    @computed_field
    @property
    def status(self) -> Literal["PAIRED", "MISSING_POSTSELL"]:
        return "PAIRED" if self.postsell_id is not None else "MISSING_POSTSELL"


class PostsellPairing(_RevisionRef):
    pairs: tuple[PhotoPair, ...]
    presell_closeup_ids: tuple[str, ...]
    postsell_closeup_ids: tuple[str, ...]
    known_defects: tuple[SummaryFinding, ...]

    @computed_field
    @property
    def missing_angles(self) -> tuple[ShoeAngle, ...]:
        return tuple(pair.angle for pair in self.pairs if pair.postsell_id is None)


class PostsellQuality(_RevisionRef):
    """Local delivery quality only. Visual coverage is still pending."""

    pair: PhotoPair
    quality: ImageQualityResult | None

    @model_validator(mode="after")
    def validate_measurement(self):
        if (self.pair.postsell_id is None) != (self.quality is None):
            raise ValueError("Quality results require a delivery photo")
        return self

    @computed_field
    @property
    def retake_reason(self) -> LocalRejectionReason | Literal["POSSIBLE_BLUR"] | None:
        if self.quality is None:
            return None
        if not self.quality.is_usable:
            return self.quality.issues[0]
        return "POSSIBLE_BLUR" if "POSSIBLE_BLUR" in self.quality.issues else None

    @computed_field
    @property
    def status(self) -> Literal["MISSING_POSTSELL", "RETAKE_REQUIRED", "READY_FOR_VISUAL_CHECK"]:
        if self.quality is None:
            return "MISSING_POSTSELL"
        return "RETAKE_REQUIRED" if self.retake_reason else "READY_FOR_VISUAL_CHECK"


class PostsellView(_InspectionOutput):
    local: PostsellQuality
    report: ShoeCoverageReport
    function_name: Literal["record_view_observations", "request_view"]
    retake_reason: RetakeReason | None

    @model_validator(mode="after")
    def validate_local_quality(self):
        if self.local.status != "READY_FOR_VISUAL_CHECK":
            raise ValueError("Visual coverage requires a usable delivery photo")
        if self.function_name == "request_view" and self.retake_reason is None:
            raise ValueError("A replacement request requires a retake reason")
        return self

    @computed_field
    @property
    def status(self) -> Literal["RETAKE_REQUIRED", "READY_FOR_COMPARISON"]:
        return "RETAKE_REQUIRED" if self.retake_reason else "READY_FOR_COMPARISON"


class PairEligibility(_RevisionRef):
    """One guided comparison decision, with the approved findings kept intact."""

    pair: PhotoPair
    baseline: ViewSummary
    known_defects: tuple[SummaryFinding, ...]
    delivery: PostsellView | PostsellQuality | None = None

    @model_validator(mode="after")
    def validate_delivery(self):
        if (self.baseline.evidence_id, self.baseline.angle) != (self.pair.presell_id, self.pair.angle):
            raise ValueError("Baseline check belongs to another pair")
        ready = self.baseline.status == "SUFFICIENT" and self.pair.postsell_id is not None
        if ready != (self.delivery is not None):
            raise ValueError("Delivery assessment requires sufficient baseline coverage and a buyer photo")
        if self.delivery is not None:
            local = self.delivery.local if isinstance(self.delivery, PostsellView) else self.delivery
            if (local.deal_id, local.revision_id, local.pair) != (self.deal_id, self.revision_id, self.pair):
                raise ValueError("Delivery check belongs to another pair")
            if self.delivery.status == "READY_FOR_VISUAL_CHECK":
                raise ValueError("Local quality alone cannot establish matching coverage")
        return self

    @computed_field
    @property
    def status(self) -> Literal[
        "COMPARABLE", "MISSING_POSTSELL", "POSTSELL_RETAKE_REQUIRED", "INSUFFICIENT_BASELINE",
    ]:
        if self.pair.postsell_id is None:
            return "MISSING_POSTSELL"
        if self.delivery is None:
            return "INSUFFICIENT_BASELINE"
        return "POSTSELL_RETAKE_REQUIRED" if self.delivery.retake_reason else "COMPARABLE"


class ComparisonObservation(_InspectionOutput):
    region: ShoeRegion
    observation: Literal[
        "NO_VISIBLE_CHANGE", "APPROVED_DEFECT_VISIBLE", "DEFECT_ONLY_ON_DELIVERY",
        "LIGHTING_DIFFERENCE", "UNCLEAR_DETAIL", "DESIGN_DIFFERENCE",
    ]
    defect_type: DefectType | None = None
    known_defect_index: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_defect(self):
        known = self.observation == "APPROVED_DEFECT_VISIBLE"
        if known != (self.known_defect_index is not None):
            raise ValueError("Only approved defects require a reference")
        if (known or self.observation == "DEFECT_ONLY_ON_DELIVERY") != (self.defect_type is not None):
            raise ValueError("Defect type must match the observation")
        return self


class ComparisonReport(_InspectionOutput):
    observations: list[ComparisonObservation] = Field(min_length=2, max_length=4)


class ComparisonFinding(ComparisonObservation):
    angle: ShoeAngle
    presell_id: str
    postsell_id: str
    known_defect: SummaryFinding | None
    classification: Literal[
        "UNCHANGED", "KNOWN_DEFECT", "POSSIBLE_NEW_DEFECT", "INSUFFICIENT_EVIDENCE", "POSSIBLE_ITEM_MISMATCH",
    ]
    description: str = Field(min_length=1, max_length=300)


class ComparisonResult(_RevisionRef):
    findings: tuple[ComparisonFinding, ...]


class SummaryFailure(InspectionPhoto):
    error_code: FailureCode


class PresellSummary(_InspectionOutput):
    deal_id: str
    revision_id: str
    category: Literal["shoes"]
    status: PresellStatus
    required_views: int
    sufficient_views: int
    missing_angles: tuple[ShoeAngle, ...]
    views: tuple[ViewSummary, ...]
    closeups: tuple[ViewSummary, ...]
    retakes: tuple[PhotoRetake, ...]
    findings: tuple[SummaryFinding, ...]
    failures: tuple[SummaryFailure, ...]
    retry: PendingRetry | None

    @computed_field
    @property
    def ready_for_review(self) -> bool:
        return self.status == "READY_FOR_REVIEW"

    @computed_field
    @property
    def finding_count(self) -> int:
        return len(self.findings)

    @computed_field
    @property
    def uncertain_count(self) -> int:
        return sum(f.visibility == "UNCERTAIN" for f in self.findings)


class ActivityEntry(_InspectionOutput):
    sequence: int
    kind: Literal["success", "finding", "uncertain", "retake", "retry", "failure"]
    started_at: AwareDatetime
    duration_ms: int
    evidence_id: str = Field(exclude=True)
    tool: str = Field(exclude=True)
    function_name: InspectionFunction | None = Field(exclude=True)
    angle: ShoeAngle | None
    status: str
    title: str
    description: str
    finding_count: int
    uncertain_count: int


class ActivityTimeline(_InspectionOutput):
    status: PresellStatus
    status_label: str
    sufficient_views: int
    required_views: int
    finding_count: int
    uncertain_count: int
    entries: tuple[ActivityEntry, ...]
    retry_at: AwareDatetime | None
    next_action: str
