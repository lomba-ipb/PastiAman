from django import forms

from apps.evidence.models import ANGLE_CHOICES, EvidenceContentType, EvidenceKind, EvidenceStage
from apps.evidence.validation import EvidenceValidationError, validate_photo_slot


class PrepareUploadForm(forms.Form):
    stage = forms.ChoiceField(
        choices=EvidenceStage.choices,
        error_messages={"required": "Tahap bukti foto wajib dipilih.", "invalid_choice": "Tahap bukti foto tidak valid."},
    )
    kind = forms.ChoiceField(
        choices=EvidenceKind.choices,
        error_messages={"required": "Jenis foto wajib dipilih.", "invalid_choice": "Jenis foto tidak valid."},
    )
    angle = forms.ChoiceField(
        choices=ANGLE_CHOICES,
        required=False,
        error_messages={"invalid_choice": "Sudut foto tidak valid untuk kategori ini."},
    )
    content_type = forms.ChoiceField(
        choices=EvidenceContentType.choices,
        required=False,
        error_messages={"invalid_choice": "Format foto tidak didukung. Gunakan foto JPEG atau PNG."},
    )

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get("kind")
        if not kind:
            return cleaned
        try:
            clean_kind, clean_angle = validate_photo_slot(kind, cleaned.get("angle") or None)
        except EvidenceValidationError as exc:
            raise forms.ValidationError(exc.message, code=exc.code) from exc
        cleaned["kind"] = clean_kind
        cleaned["angle"] = clean_angle
        cleaned["content_type"] = cleaned.get("content_type") or None
        return cleaned
