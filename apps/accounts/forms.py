from django import forms
from django.contrib.auth import authenticate, get_user_model, password_validation
from django.contrib.auth.forms import PasswordChangeForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile

from .models import Profile

User = get_user_model()
MAX_PROFILE_PHOTO_SIZE = 4 * 1024 * 1024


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

PASSWORD_ERROR_MESSAGES = {
    "password_too_short": "Kata sandi minimal terdiri dari 8 karakter.",
    "password_too_similar": "Kata sandi terlalu mirip dengan data akunmu.",
    "password_too_common": "Kata sandi terlalu umum dan mudah ditebak.",
    "password_entirely_numeric": "Kata sandi tidak boleh hanya berisi angka.",
}

class RegisterForm(UserCreationForm):
    error_messages = {
        "password_mismatch": "Konfirmasi kata sandi tidak cocok.",
    }

    full_name = forms.CharField(
        label="Nama lengkap",
        max_length=150,
        error_messages={"required": "Nama lengkap wajib diisi."},
        widget=forms.TextInput(attrs={
            "placeholder": "Masukkan nama lengkap",
            "autocomplete": "name",
            "class": "auth-input pl-11",
        }),
    )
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

    class Meta:
        model = User
        fields = ("full_name", "username", "email")
        error_messages = {
            "username": {
                "unique": "Nama pengguna ini sudah digunakan.",
            },
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["username"].label = "Nama pengguna"
        self.fields["username"].error_messages.update({
            "required": "Nama pengguna wajib diisi.",
            "invalid": "Gunakan huruf, angka, atau karakter @/./+/-/_ saja.",
        })
        self.fields["username"].widget.attrs.update({
            "placeholder": "Buat nama pengguna",
            "autocomplete": "username",
            "class": "auth-input pl-11",
        })

        self.fields["password1"].label = "Kata sandi"
        self.fields["password1"].error_messages["required"] = (
            "Kata sandi wajib diisi."
        )
        self.fields["password1"].widget.attrs.update({
            "placeholder": "Buat kata sandi",
            "autocomplete": "new-password",
            "class": "auth-input pl-11 pr-12",
        })

        self.fields["password2"].label = "Konfirmasi kata sandi"
        self.fields["password2"].error_messages["required"] = (
            "Konfirmasi kata sandi wajib diisi."
        )
        self.fields["password2"].widget.attrs.update({
            "placeholder": "Ulangi kata sandi",
            "autocomplete": "new-password",
            "class": "auth-input pl-11 pr-12",
        })

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Email ini sudah terdaftar.")
        return email

    def _post_clean(self):
        forms.ModelForm._post_clean(self)
        password = self.cleaned_data.get("password2")
        if password:
            self.instance.first_name = self.cleaned_data.get("full_name", "")
            try:
                password_validation.validate_password(password, self.instance)
            except forms.ValidationError as error:
                for item in error.error_list:
                    message = PASSWORD_ERROR_MESSAGES.get(
                        item.code, item.message
                    )
                    self.add_error("password1", message)

    def save(self, commit=True):
        user = super().save(commit=False)
        user.first_name = self.cleaned_data["full_name"]
        user.email = self.cleaned_data["email"]
        if commit:
            user.save()
        return user


class ProfileAccountForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("first_name", "username", "email")
        error_messages = {
            "username": {"unique": "Nama pengguna ini sudah digunakan."},
        }
        labels = {
            "first_name": "Nama lengkap",
            "username": "Nama pengguna",
            "email": "Email",
        }
        widgets = {
            "first_name": forms.TextInput(attrs={"autocomplete": "name"}),
            "username": forms.TextInput(attrs={"autocomplete": "username"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        self.fields["first_name"].error_messages["required"] = (
            "Nama lengkap wajib diisi."
        )
        self.fields["email"].required = True
        self.fields["email"].error_messages["required"] = "Email wajib diisi."
        self.fields["email"].disabled = True
        self.fields["email"].help_text = "Email akun belum dapat diubah."
        self.fields["username"].error_messages.update({
            "required": "Nama pengguna wajib diisi.",
            "invalid": "Gunakan huruf, angka, atau karakter @/./+/-/_ saja.",
        })


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ("domicile", "whatsapp", "instagram", "facebook", "photo")
        labels = {
            "domicile": "Domisili",
            "whatsapp": "WhatsApp",
            "instagram": "Instagram",
            "facebook": "Facebook",
            "photo": "Foto profil",
        }
        widgets = {
            "domicile": forms.TextInput(attrs={"autocomplete": "address-level2"}),
            "whatsapp": forms.TelInput(attrs={"autocomplete": "tel"}),
            "instagram": forms.TextInput(attrs={"placeholder": "@namapengguna"}),
            "facebook": forms.TextInput(attrs={"placeholder": "Nama pengguna Facebook"}),
            "photo": forms.FileInput(attrs={"accept": "image/*"}),
        }

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if isinstance(photo, UploadedFile) and photo.size > MAX_PROFILE_PHOTO_SIZE:
            raise ValidationError("Ukuran foto maksimal 4 MB.")
        return photo


class NotificationPreferencesForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = (
            "notify_transaction_invites",
            "notify_condition_changes",
            "notify_transaction_status",
            "notify_new_login",
        )


class ProfilePasswordChangeForm(PasswordChangeForm):
    error_messages = {
        **PasswordChangeForm.error_messages,
        "password_mismatch": "Konfirmasi kata sandi tidak cocok.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["old_password"].label = "Kata sandi saat ini"
        self.fields["old_password"].error_messages["required"] = (
            "Kata sandi saat ini wajib diisi."
        )
        self.error_messages["password_incorrect"] = (
            "Kata sandi saat ini tidak benar. Coba lagi."
        )
        self.fields["new_password1"].label = "Kata sandi baru"
        self.fields["new_password1"].error_messages["required"] = (
            "Kata sandi baru wajib diisi."
        )
        self.fields["new_password1"].help_text = (
            "Gunakan minimal 8 karakter dan jangan memakai kata sandi umum."
        )
        self.fields["new_password2"].label = "Ulangi kata sandi baru"
        self.fields["new_password2"].error_messages["required"] = (
            "Konfirmasi kata sandi wajib diisi."
        )
        self.fields["new_password2"].help_text = "Masukkan kembali kata sandi baru yang sama."

    def validate_password_for_user(self, user, password_field_name="new_password2"):
        password = self.cleaned_data.get(password_field_name)
        if not password:
            return
        try:
            password_validation.validate_password(password, user)
        except ValidationError as error:
            for item in error.error_list:
                message = PASSWORD_ERROR_MESSAGES.get(item.code, item.message)
                self.add_error(password_field_name, message)
