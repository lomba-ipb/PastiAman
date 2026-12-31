"""Indonesian activity for one authorized presell revision."""

from collections import Counter
from collections.abc import Iterable

from django.utils.text import get_text_list

from .agent import build_presell_summary
from .persistence import validate_execution_record
from .schemas import (
    ActivityEntry, ActivityTimeline, DefectObservation, InspectionExecutionRecord, PresellProgress, PresellSummary,
)

VIEW_LABELS = {
    "front": "tampak depan", "back": "tampak belakang", "left": "sisi kiri", "right": "sisi kanan",
    "top": "tampak atas", "sole": "sol sepatu", None: "detail kerusakan",
}
_DEFECTS = {
    "SCRATCH": "goresan", "SCUFF": "bekas gesekan", "STAIN": "noda", "TEAR": "sobekan",
    "SOLE_WEAR": "keausan sol", "SEPARATION": "bagian yang terlepas", "OTHER": "kerusakan lainnya",
}
_RETAKES = {
    "POSSIBLE_BLUR": "Foto terlihat buram. Pegang kamera dengan stabil saat memotret.",
    "INCOMPLETE_VIEW": "Sebagian sepatu terpotong. Pastikan seluruh bagian yang diminta terlihat.",
    "WRONG_ANGLE": "Sudut foto belum sesuai. Ikuti arah pengambilan foto yang diminta.",
    "UNKNOWN_ANGLE": "Sudut foto sulit dikenali. Ikuti panduan pengambilan foto.",
    "ITEM_NOT_VISIBLE": "Sepatu tidak terlihat jelas. Pastikan sepatu berada di dalam bingkai.",
    "UNCLEAR_VIEW": "Detail sepatu kurang jelas. Perbaiki pencahayaan.",
    "LOW_RESOLUTION": "Resolusi foto terlalu rendah. Gunakan foto beresolusi lebih tinggi.",
    "IMAGE_TOO_LARGE": "Ukuran foto terlalu besar. Pilih foto dengan ukuran yang lebih kecil.",
    "INVALID_IMAGE": "Foto tidak dapat dibaca. Gunakan foto JPEG atau PNG.",
}
_FAILURES = {
    "EVIDENCE_MISSING": "Foto tidak ditemukan.",
    "EVIDENCE_UNAVAILABLE": "Foto belum dapat diakses.",
    "INVALID_PROVIDER_RESPONSE": "Hasil pemeriksaan tidak dapat digunakan.",
    "PROVIDER_CONFIGURATION": "Layanan pemeriksaan belum siap.",
    "PROVIDER_UNAVAILABLE": "Layanan pemeriksaan sementara tidak tersedia.",
    "PROVIDER_ERROR": "Layanan tidak dapat menyelesaikan pemeriksaan.",
}
_STATUS = {
    "PENDING": "Menunggu pemeriksaan", "IN_PROGRESS": "Pemeriksaan berlangsung",
    "RETRY_PENDING": "Menunggu percobaan ulang", "FAILED": "Pemeriksaan gagal",
    "NEEDS_EVIDENCE": "Foto perlu dilengkapi", "READY_FOR_REVIEW": "Siap ditinjau",
}
_ENTRY_LABELS = {
    "success": "Selesai", "finding": "Perlu ditinjau", "uncertain": "Perlu dikonfirmasi",
    "retake": "Foto ulang", "retry": "Gagal sementara", "failure": "Pemeriksaan gagal",
}


def _next_action(summary: PresellSummary) -> str:
    if summary.status == "PENDING":
        return "Mulai pemeriksaan setelah semua foto siap."
    if summary.ready_for_review:
        if summary.uncertain_count:
            return "Konfirmasikan temuan yang belum pasti dengan pihak lain sebelum menyetujui kondisi barang."
        return "Tinjau foto dan hasil pemeriksaan sebelum menyetujui kondisi barang."
    if summary.retry:
        return f"{_FAILURES[summary.retry.error_code]} Tunggu hingga waktu percobaan ulang."
    if summary.failures:
        return "Pemeriksaan terhenti. Hubungi tim bantuan untuk melanjutkan."
    if summary.status == "NEEDS_EVIDENCE":
        for photo in summary.views:
            if photo.status == "MISSING":
                return f"Unggah foto {VIEW_LABELS[photo.angle]}."
            if photo.retake_reason:
                return f"Unggah ulang foto {VIEW_LABELS[photo.angle]}. {_RETAKES[photo.retake_reason]}"
    return "Lanjutkan pemeriksaan foto yang tersisa."


def _describe_findings(defects: list[DefectObservation]) -> str:
    sentences = []
    for visibility, prefix in (("CLEAR", "Indikasi"), ("UNCERTAIN", "Kemungkinan")):
        counts = Counter(_DEFECTS[d.type] for d in defects if d.visibility == visibility)
        if counts:
            labels = [name if count == 1 else f"{name} ({count})" for name, count in counts.items()]
            sentences.append(f"{prefix} {get_text_list(labels, 'dan')}.")
    return " ".join(sentences)


def _entry(record: InspectionExecutionRecord, terminal: bool) -> ActivityEntry:
    step = record.step
    uncertain = 0
    if step.outcome == "FAILED":
        kind = "failure" if terminal else "retry"
        description = _FAILURES[step.error_code]
    elif step.outcome == "RETAKE_REQUIRED":
        kind, description = "retake", _RETAKES[step.retake_reason]
    elif step.defect_count:
        defects = record.result.defects
        uncertain = sum(d.visibility == "UNCERTAIN" for d in defects)
        kind = "uncertain" if uncertain else "finding"
        description = _describe_findings(defects)
    else:
        kind, description = "success", "Tidak ada indikasi kerusakan yang terdeteksi pada foto ini."
    return ActivityEntry(
        sequence=record.sequence, started_at=step.started_at, duration_ms=step.duration_ms,
        evidence_id=step.evidence_id, tool=step.tool, function_name=step.function_name, angle=step.angle,
        kind=kind, status=_ENTRY_LABELS[kind], title=f"Foto {VIEW_LABELS[step.angle]}", description=description,
        finding_count=step.defect_count, uncertain_count=uncertain,
    )


def build_activity_timeline(
    progress: PresellProgress, records: Iterable[InspectionExecutionRecord],
) -> ActivityTimeline:
    """Show only supplied attempts. Coverage can include results inherited from an earlier revision."""
    summary = build_presell_summary(progress)
    entries = []
    for record in sorted(records, key=lambda item: item.sequence):
        if entries and entries[-1].sequence == record.sequence:
            raise ValueError("Duplicate activity sequence")
        validate_execution_record(progress, record)
        terminal = summary.status == "FAILED" and record.sequence == len(progress.steps)
        entries.append(_entry(record, terminal))
    return ActivityTimeline(
        status=summary.status, status_label=_STATUS[summary.status], next_action=_next_action(summary),
        sufficient_views=summary.sufficient_views, required_views=summary.required_views,
        finding_count=summary.finding_count, uncertain_count=summary.uncertain_count,
        entries=tuple(entries), retry_at=summary.retry.retry_at if summary.retry else None,
    )
