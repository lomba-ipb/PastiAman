from django import forms
from django.contrib.auth import authenticate, get_user_model

User = get_user_model()


class LoginForm(forms.Form):
    email = forms.EmailField(
        label="Email",
        error_messages={
            "required": "Email wajib diisi.",
            "invalid": "Format email tidak valid.",
        },
        widget=forms.EmailInput(attrs={
            "placeholder": "nama@contoh.com",
            "autocomplete": "email",
            "class": "auth-input pl-11",
        }),
    )
    password = forms.CharField(
        label="Kata sandi",
        strip=False,
        error_messages={
            "required": "Kata sandi wajib diisi.",
        },
        widget=forms.PasswordInput(attrs={
            "placeholder": "Masukkan kata sandi",
            "autocomplete": "current-password",
            "class": "auth-input pl-11 pr-12",
        }),
    )
    remember_me = forms.BooleanField(
        label="Ingat saya",
        required=False,
        widget=forms.CheckboxInput(attrs={
            "class": "size-4 rounded border-[#cbd5e1] accent-brand",
        }),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned_data = super().clean()
        email = cleaned_data.get("email")
        password = cleaned_data.get("password")

        if email and password:
            user = User.objects.filter(email__iexact=email).first()

            if user:
                self.user = authenticate(
                    self.request,
                    username=user.get_username(),
                    password=password,
                )

            if self.user is None:
                raise forms.ValidationError(
                    "Email atau kata sandi yang kamu masukkan salah."
                )

        return cleaned_data