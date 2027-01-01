import json
from collections.abc import Callable, Iterable, Mapping

from django.core.exceptions import PermissionDenied
from PIL import Image
from pydantic import BaseModel, ValidationError

from apps.evidence.angles import REQUIRED_ANGLES, SHOE_REGIONS, ShoeAngle
from integrations import gemini

from . import prompts, quality
from .schemas import (
    ComparisonDeal, ComparisonEvidence, ComparisonFinding, ComparisonReport, ComparisonResult,
    ComparisonRevision, CoverageResult, DefectCloseupReport, DefectCloseupResult, ImageQualityResult,
    InspectionFailure, InspectionPhoto, PairEligibility, PhotoPair,
    PostsellPairing, PostsellQuality, PostsellView, RetakeReason, RevisionApproval,
    ShoeCoverageReport, ShoeViewReport, VisualInspectionResult,
)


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


def pair_postsell_photos(
    *, deal: ComparisonDeal, revision: ComparisonRevision, approvals: Iterable[RevisionApproval],
    presell: Iterable[ComparisonEvidence], postsell: Iterable[ComparisonEvidence],
) -> PostsellPairing:
    """Match authorized evidence to the locked snapshot without reading any images."""
    scope = (deal.deal_id, deal.locked_revision_id)
    if revision.locked is not True or (revision.deal_id, revision.revision_id) != scope:
        raise ValueError("Expected the deal's locked condition revision")
    participants = {deal.buyer_id, deal.seller_id}
    approvals = tuple(approvals)
    if (
        len(participants) != 2 or len(approvals) != 2
        or {a.user_id for a in approvals} != participants
        or any(a.approved is not True or (a.deal_id, a.revision_id) != scope for a in approvals)
    ):
        raise ValueError("Both participants must approve the locked revision")

    def reference(photo: InspectionPhoto):
        return photo.evidence_id, photo.kind, photo.angle

    baseline = {reference(p) for p in revision.photos}
    seen = set()

    def index(records: Iterable[ComparisonEvidence], stage: str, uploader_id: str):
        guided, details = {}, []
        for photo in records:
            if (
                (photo.deal_id, photo.revision_id) != scope
                or photo.stage != stage or photo.uploader_id != uploader_id
            ):
                raise ValueError("Evidence outside the authorized comparison")
            if photo.evidence_id in seen:
                raise ValueError("Duplicate evidence ID")
            seen.add(photo.evidence_id)
            if photo.kind == "CLOSEUP":
                details.append(photo.evidence_id)
            elif photo.angle in guided:
                raise ValueError("Duplicate guided angle")
            else:
                guided[photo.angle] = photo.evidence_id
        return guided, tuple(sorted(details))

    presell = tuple(presell)
    before, before_details = index(presell, "PRESELL", deal.seller_id)
    if len(presell) != len(revision.photos) or {reference(p) for p in presell} != baseline:
        raise ValueError("Presell evidence differs from the approved photos")
    if any(reference(defect) not in baseline for defect in revision.known_defects):
        raise ValueError("Known defect outside the approved photos")
    if not check_photo_coverage(revision.category, before).is_complete:
        raise ValueError("Incomplete presell baseline")
    after, after_details = index(postsell, "POSTSELL", deal.buyer_id)
    return PostsellPairing(
        deal_id=deal.deal_id, revision_id=revision.revision_id, known_defects=revision.known_defects,
        presell_closeup_ids=before_details, postsell_closeup_ids=after_details,
        pairs=tuple(
            PhotoPair(angle=angle, presell_id=before[angle], postsell_id=after.get(angle))
            for angle in REQUIRED_ANGLES[revision.category]
        ),
    )


def load_evidence_image(evidence_id: str, load_image: Callable[[str], bytes]) -> bytes | InspectionFailure:
    """Read once through the caller's access check and sanitize storage failures."""
    try:
        data = load_image(evidence_id)
    except (PermissionDenied, PermissionError):
        raise PermissionDenied from None
    except (FileNotFoundError, KeyError):
        data = None
    except OSError:
        return InspectionFailure(error_code="EVIDENCE_UNAVAILABLE")
    if not isinstance(data, bytes):
        return InspectionFailure(error_code="EVIDENCE_MISSING")
    return data


def check_postsell_quality(
    pairing: PostsellPairing, angle: ShoeAngle, load_image: Callable[[str], bytes],
) -> PostsellQuality | InspectionFailure:
    """Check one guided buyer photo from an authorized pair_postsell_photos result."""
    local, _ = _prepare_postsell_photo(pairing, angle, load_image)
    return local


def get_photo_pair(pairing: PostsellPairing, angle: ShoeAngle) -> PhotoPair:
    pairs = {pair.angle: pair for pair in pairing.pairs}
    if angle not in pairs or len(pairs) != len(pairing.pairs):
        raise ValueError("Expected one pair for the requested angle")
    ids = [*pairing.presell_closeup_ids, *pairing.postsell_closeup_ids]
    ids.extend(p.presell_id for p in pairing.pairs)
    ids.extend(p.postsell_id for p in pairing.pairs if p.postsell_id is not None)
    if len(ids) != len(set(ids)):
        raise ValueError("Ambiguous evidence reference")
    return pairs[angle]


def _prepare_postsell_photo(
    pairing: PostsellPairing, angle: ShoeAngle, load_image: Callable[[str], bytes],
) -> tuple[PostsellQuality | InspectionFailure, bytes | None]:
    pair = get_photo_pair(pairing, angle)
    data = None
    measured = None
    if pair.postsell_id is not None:
        data = load_evidence_image(pair.postsell_id, load_image)
        if isinstance(data, InspectionFailure):
            return data, None
        measured = check_image_quality(data)
    return PostsellQuality(
        deal_id=pairing.deal_id, revision_id=pairing.revision_id, pair=pair, quality=measured,
    ), data


def check_postsell_coverage(
    pairing: PostsellPairing, angle: ShoeAngle, load_image: Callable[[str], bytes],
) -> PostsellQuality | PostsellView | InspectionFailure:
    """Only the buyer's locally accepted original may reach Gemini."""
    local, data = _prepare_postsell_photo(pairing, angle, load_image)
    if data is None or isinstance(local, InspectionFailure) or local.status != "READY_FOR_VISUAL_CHECK":
        return local

    instruction = prompts.POSTSELL_VIEW.format(angle=angle, regions=", ".join(SHOE_REGIONS[angle]))
    name, report = _request_checked_photo(data, instruction, ShoeCoverageReport, prompts.VIEW_FUNCTIONS)
    reason, _ = _assess_view(report, angle)
    if name == "request_view" and reason is None:
        raise gemini.InvalidGeminiResponse("Unsupported retake proposal")
    return PostsellView(local=local, report=report, function_name=name, retake_reason=reason)


_COMPARISON_OUTCOMES = {
    "NO_VISIBLE_CHANGE": ("UNCHANGED", "Tidak terlihat perubahan pada bagian ini."),
    "APPROVED_DEFECT_VISIBLE": ("KNOWN_DEFECT", "Indikasi yang tercatat sebelumnya masih terlihat."),
    "DEFECT_ONLY_ON_DELIVERY": ("POSSIBLE_NEW_DEFECT", "Indikasi kerusakan hanya terlihat pada foto penerimaan."),
    "LIGHTING_DIFFERENCE": ("INSUFFICIENT_EVIDENCE", "Perbedaan pencahayaan menyulitkan perbandingan."),
    "UNCLEAR_DETAIL": ("INSUFFICIENT_EVIDENCE", "Detail bagian ini sulit dibandingkan."),
    "DESIGN_DIFFERENCE": ("POSSIBLE_ITEM_MISMATCH", "Desain bagian ini tampak berbeda dan perlu ditinjau."),
}


def require_comparable_pair(pairing: PostsellPairing, eligibility: PairEligibility) -> PhotoPair:
    # A copied decision may still carry the checks for a superseded photo.
    PairEligibility.model_validate(dict(eligibility))
    pair = get_photo_pair(pairing, eligibility.pair.angle)
    baseline = eligibility.baseline
    if (
        eligibility.status != "COMPARABLE" or eligibility.pair != pair
        or (eligibility.deal_id, eligibility.revision_id) != (pairing.deal_id, pairing.revision_id)
        or eligibility.known_defects != pairing.known_defects
        or baseline.status != "SUFFICIENT" or baseline.retake_reason
        or baseline.missing_regions or baseline.partial_regions or baseline.unclear_regions
        or not isinstance(eligibility.delivery, PostsellView)
    ):
        raise ValueError("Expected a comparable pair from the current approved revision")
    reason, _ = _assess_view(eligibility.delivery.report, pair.angle)
    if reason:
        raise ValueError("Delivery coverage no longer supports comparison")
    return pair


class InvalidComparisonOriginal(ValueError):
    """An original failed local quality checks after eligibility was established."""


def compare_photo_pair(
    pairing: PostsellPairing, eligibility: PairEligibility, originals: Mapping[str, bytes],
    *, before_request: Callable[[], None] | None = None,
) -> ComparisonResult:
    """Compare two authorized originals keyed by their immutable evidence IDs."""
    pair = require_comparable_pair(pairing, eligibility)
    before, after = originals.get(pair.presell_id), originals.get(pair.postsell_id)
    for data in (before, after):
        if not isinstance(data, bytes):
            raise ValueError("Both comparison originals are required")
        measured = check_image_quality(data)
        if not measured.is_usable or "POSSIBLE_BLUR" in measured.issues:
            raise InvalidComparisonOriginal("Unusable comparison original")
    defects = [
        defect.model_dump(include={"type", "location", "description", "visibility"}) | {"known_defect_index": i}
        for i, defect in enumerate(pairing.known_defects)
        if defect.evidence_id == pair.presell_id and defect.angle == pair.angle
    ]
    instruction = prompts.POSTSELL_COMPARISON.format(angle=pair.angle, regions=", ".join(SHOE_REGIONS[pair.angle]))
    if before_request is not None:
        before_request()
    _, arguments = gemini.request_image_pair_function(
        presell=(before, _photo_mime(before)), postsell=(after, _photo_mime(after)),
        context=json.dumps(defects, ensure_ascii=False), instruction=instruction,
        schema=ComparisonReport.model_json_schema(), functions=prompts.COMPARISON_FUNCTIONS,
    )
    return record_comparison_observations(pairing, eligibility, arguments)


def record_comparison_observations(
    pairing: PostsellPairing, eligibility: PairEligibility, arguments: dict,
) -> ComparisonResult:
    """Bind one complete region report to the authorized pair without reading either original."""
    pair = require_comparable_pair(pairing, eligibility)
    try:
        report = ComparisonReport.model_validate(arguments)
    except ValidationError:
        raise gemini.InvalidGeminiResponse("Invalid comparison observations") from None
    required = SHOE_REGIONS[pair.angle]
    rows = {row.region: row for row in report.observations}
    if len(rows) != len(report.observations) or rows.keys() != set(required):
        raise gemini.InvalidGeminiResponse("Expected one comparison per required region")

    findings = []
    referenced = set()
    for region in required:
        row = rows[region]
        approved = None
        index = row.known_defect_index
        if index is not None:
            if index in referenced or index >= len(pairing.known_defects):
                raise gemini.InvalidGeminiResponse("Repeated or unknown approved defect")
            referenced.add(index)
            approved = pairing.known_defects[index]
            if (approved.evidence_id, approved.angle, approved.type) != (
                pair.presell_id, pair.angle, row.defect_type,
            ):
                raise gemini.InvalidGeminiResponse("Approved defect does not match the photo or type")
        classification, description = _COMPARISON_OUTCOMES[row.observation]
        findings.append(ComparisonFinding(
            **row.model_dump(), angle=pair.angle, presell_id=pair.presell_id, postsell_id=pair.postsell_id,
            known_defect=approved, classification=classification, description=description,
        ))
    return ComparisonResult(deal_id=pairing.deal_id, revision_id=pairing.revision_id, findings=tuple(findings))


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
    report: ShoeCoverageReport, expected_angle: str, *, incomplete: bool, unclear: bool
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


class PhotoRejected(ValueError):
    """A local quality rejection before any provider request."""

    def __init__(self, quality_result: ImageQualityResult):
        super().__init__("Photo requires replacement")
        self.reason = quality_result.issues[0]


def _request_photo_report[Report: BaseModel](
    image_bytes: bytes, instruction: str, report_type: type[Report], functions: dict[str, str],
) -> tuple[str, Report, ImageQualityResult]:
    image_quality = check_image_quality(image_bytes)
    if not image_quality.is_usable:
        raise PhotoRejected(image_quality)
    name, report = _request_checked_photo(image_bytes, instruction, report_type, functions)
    return name, report, image_quality


def _photo_mime(image_bytes: bytes) -> str:
    # The quality check has verified the input is a still JPEG or PNG.
    return "image/jpeg" if image_bytes.startswith(b"\xff\xd8") else "image/png"


def _request_checked_photo[Report: BaseModel](
    image_bytes: bytes, instruction: str, report_type: type[Report], functions: dict[str, str],
) -> tuple[str, Report]:
    name, arguments = gemini.request_image_function(
        image_bytes, _photo_mime(image_bytes), instruction, report_type.model_json_schema(), functions,
    )
    try:
        return name, report_type.model_validate(arguments)
    except ValidationError:
        raise gemini.InvalidGeminiResponse("Invalid photo inspection output") from None


def inspect_photo_view(category: str, expected_angle: str, image_bytes: bytes) -> VisualInspectionResult:
    """Check the requested view and visible defects in one authorized presell photo."""
    if category != "shoes" or expected_angle not in SHOE_REGIONS:
        raise ValueError("Unsupported category or photo angle")
    required = SHOE_REGIONS[expected_angle]
    instruction = prompts.SHOE_VIEW.format(angle=expected_angle, regions=", ".join(required))
    name, report, image_quality = _request_photo_report(
        image_bytes, instruction, ShoeViewReport, prompts.VIEW_FUNCTIONS,
    )

    reason, coverage = _assess_view(report, expected_angle)
    if report.defects and reason:
        raise gemini.InvalidGeminiResponse("Defects reported without sufficient evidence")

    if reason is None and "POSSIBLE_BLUR" in image_quality.issues:
        reason = "POSSIBLE_BLUR"

    if name == "request_view":
        return request_view(report, reason, **coverage)
    if name == "record_view_observations":
        return record_view_observations(report, reason, **coverage)
    raise gemini.InvalidGeminiResponse("Unexpected guided inspection function")


def _assess_view(report: ShoeCoverageReport, expected_angle: str):
    required = SHOE_REGIONS[expected_angle]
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
    return reason, dict(missing_regions=missing, partial_regions=partial, unclear_regions=unclear)


def inspect_defect_closeup(category: str, image_bytes: bytes) -> DefectCloseupResult:
    """Inspect one authorized presell detail independently of guided coverage."""
    if category != "shoes":
        raise ValueError("Unsupported item category")
    name, report, image_quality = _request_photo_report(
        image_bytes, prompts.SHOE_CLOSEUP, DefectCloseupReport, prompts.CLOSEUP_FUNCTIONS,
    )
    if report.detail_clear and not report.item_visible:
        raise gemini.InvalidGeminiResponse("Clear detail reported for an absent shoe")
    if report.defects and not report.detail_clear:
        raise gemini.InvalidGeminiResponse("Defects reported without a clear detail")

    reason = None
    if not report.item_visible:
        reason = "ITEM_NOT_VISIBLE"
    elif not report.detail_clear:
        reason = "UNCLEAR_VIEW"
    elif "POSSIBLE_BLUR" in image_quality.issues:
        reason = "POSSIBLE_BLUR"

    if name == "request_view":
        return request_view(report, reason)
    if name == "record_closeup_observations":
        return record_closeup_observations(report, reason)
    raise gemini.InvalidGeminiResponse("Unexpected close-up inspection function")


def record_view_observations(
    report: ShoeViewReport, reason: RetakeReason | None, **coverage,
) -> VisualInspectionResult:
    return VisualInspectionResult(
        **report.model_dump(exclude={"defects"}), **coverage,
        function_name="record_view_observations",
        defects=report.defects if reason is None else [],
        evidence_sufficient=reason is None, retake_reason=reason,
    )


def record_closeup_observations(
    report: DefectCloseupReport, reason: RetakeReason | None,
) -> DefectCloseupResult:
    return DefectCloseupResult(
        **report.model_dump(exclude={"defects"}),
        function_name="record_closeup_observations",
        defects=report.defects if reason is None else [],
        detail_sufficient=reason is None,
        retake_reason=reason,
    )


def request_view(
    report: ShoeViewReport | DefectCloseupReport, reason: RetakeReason | None, **coverage,
) -> VisualInspectionResult | DefectCloseupResult:
    """A proposal can only request a replacement for the current, independently rejected photo."""
    if reason is None or report.defects:
        raise gemini.InvalidGeminiResponse("Unsupported retake proposal")
    if isinstance(report, ShoeViewReport):
        return VisualInspectionResult(
            **report.model_dump(), **coverage, function_name="request_view",
            evidence_sufficient=False, retake_reason=reason,
        )
    return DefectCloseupResult(
        **report.model_dump(), function_name="request_view", detail_sufficient=False, retake_reason=reason,
    )
