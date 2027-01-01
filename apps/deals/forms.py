from django import forms

from apps.deals.models import DealRole

INPUT_ATTRS = {"class": "deal-input"}
TEXTAREA_ATTRS = {"class": "deal-input", "rows": 3}

class DealRevisionForm(forms.Form):
    item_name = forms.CharField(
        max_length=200,
        label="Nama barang",
        widget=forms.TextInput(
            attrs={**INPUT_ATTRS, "placeholder": "Contoh: Nike Air Force 1 putih"}
        ),
    )
    item_size = forms.CharField(
        max_length=60,
        required=False,
        label="Ukuran / varian",
        widget=forms.TextInput(attrs={**INPUT_ATTRS, "placeholder": "Contoh: 42"}),
    )
    price = forms.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=0,
        required=False,
        label="Harga (Rp)",
        widget=forms.NumberInput(
            attrs={**INPUT_ATTRS, "placeholder": "650000", "step": "1000"}
        ),
    )
    description = forms.CharField(
        required=False,
        label="Deskripsi / pesan awal",
        widget=forms.Textarea(
            attrs={
                **TEXTAREA_ATTRS,
                "placeholder": "Tulis kondisi singkat atau pesan untuk lawan transaksi.",
            }
        ),
    )
    known_defects = forms.CharField(
        required=False,
        label="Minus / cacat yang diketahui",
        widget=forms.Textarea(
            attrs={
                **TEXTAREA_ATTRS,
                "placeholder": "Contoh: Lecet ringan di ujung sepatu kiri.",
            }
        ),
    )
    shipping_terms = forms.CharField(
        max_length=255,
        required=False,
        label="Ketentuan pengiriman",
        widget=forms.TextInput(
            attrs={**INPUT_ATTRS, "placeholder": "Contoh: Ongkir ditanggung pembeli."}
        ),
    )

class DealDraftForm(DealRevisionForm):
    creator_role = forms.ChoiceField(
        choices=DealRole.choices,
        initial=DealRole.SELLER,
        widget=forms.HiddenInput(),
    )

class DealQuestionForm(forms.Form):
    photo_label = forms.CharField(
        max_length=120,
        required=False,
        label="Bagian / sudut barang (opsional)",
        widget=forms.TextInput(
            attrs={**INPUT_ATTRS, "placeholder": "Contoh: Ujung sepatu kiri"}
        ),
    )
    question_text = forms.CharField(
        label="Pertanyaan",
        widget=forms.Textarea(
            attrs={
                **TEXTAREA_ATTRS,
                "placeholder": "Tanyakan detail kondisi, minus, atau kelengkapan barang.",
            }
        ),
    )

class DealAnswerForm(forms.Form):
    answer_text = forms.CharField(
        label="Jawaban",
        widget=forms.Textarea(
            attrs={
                **TEXTAREA_ATTRS,
                "placeholder": "Tulis jawaban yang jelas untuk pertanyaan ini.",
            }
        ),
    )