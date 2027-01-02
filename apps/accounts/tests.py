from io import BytesIO
import os
import tempfile
import smtplib
from unittest.mock import PropertyMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import AnonymousUser
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.db import IntegrityError
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.contrib.messages import get_messages
from PIL import Image

from config import settings as project_settings

from .forms import ProfileAccountForm, ProfilePasswordChangeForm
from .models import Profile
from .services import send_login_notification

User = get_user_model()


class ProfileModelTests(TestCase):
    def test_profile_stores_optional_contact_details_and_photo_path(self):
        user = User.objects.create_user(
            username="rani",
            email="rani@example.com",
        )
        profile = Profile.objects.create(
            user=user,
            domicile="Bogor, Jawa Barat",
            whatsapp="+62 812 3456 7890",
            instagram="@raniputri",
            facebook="rani.putri",
        )

        self.assertEqual(user.profile, profile)
        self.assertEqual(profile.domicile, "Bogor, Jawa Barat")
        self.assertEqual(profile.whatsapp, "+62 812 3456 7890")
        self.assertEqual(profile.instagram, "@raniputri")
        self.assertEqual(profile.facebook, "rani.putri")
        self.assertFalse(profile.photo)

    def test_user_can_have_only_one_profile(self):
        user = User.objects.create_user(username="rani")
        Profile.objects.create(user=user)

        with self.assertRaises(IntegrityError):
            Profile.objects.create(user=user)


class ProfilePageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="rani",
            email="rani@example.com",
            first_name="Rani Putri",
            password="PastiAman123!",
        )
        self.profile_url = reverse("accounts:profile")
        self.edit_url = reverse("accounts:profile-edit")

    def test_profile_page_requires_login(self):
        response = self.client.get(self.profile_url)

        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?next={self.profile_url}",
            fetch_redirect_response=False,
        )

    def test_profile_page_shows_account_and_contact_details(self):
        self.client.force_login(self.user)
        Profile.objects.create(
            user=self.user,
            domicile="Bogor, Jawa Barat",
            whatsapp="+62 812 3456 7890",
            instagram="@raniputri",
        )

        response = self.client.get(self.profile_url)

        self.assertTemplateUsed(response, "accounts/profile.html")
        self.assertContains(response, "Profil saya")
        self.assertContains(response, "Rani Putri")
        self.assertContains(response, "Bogor, Jawa Barat")
        self.assertContains(response, "+62 812 3456 7890")
        self.assertContains(response, "@raniputri")

    def test_profile_edit_requires_login(self):
        response = self.client.get(self.edit_url)

        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?next={self.edit_url}",
            fetch_redirect_response=False,
        )

    def test_profile_edit_renders_form_and_keeps_email_read_only(self):
        self.client.force_login(self.user)

        response = self.client.get(self.edit_url)

        self.assertTemplateUsed(response, "accounts/profile_edit.html")
        self.assertContains(response, "Simpan perubahan")
        self.assertContains(response, "maksimal 4 MB.")
        self.assertTrue(response.context["user_form"].fields["email"].disabled)

    def test_profile_and_password_forms_use_indonesian_required_messages(self):
        account_form = ProfileAccountForm(
            data={"first_name": "", "username": ""}, instance=self.user
        )
        password_form = ProfilePasswordChangeForm(
            user=self.user,
            data={"old_password": "", "new_password1": "", "new_password2": ""},
        )

        self.assertFalse(account_form.is_valid())
        self.assertIn("Nama lengkap wajib diisi.", account_form.errors["first_name"])
        self.assertIn("Nama pengguna wajib diisi.", account_form.errors["username"])
        self.assertFalse(password_form.is_valid())
        self.assertIn("Kata sandi saat ini wajib diisi.", password_form.errors["old_password"])
        self.assertIn("Kata sandi baru wajib diisi.", password_form.errors["new_password1"])
        self.assertIn("Konfirmasi kata sandi wajib diisi.", password_form.errors["new_password2"])

    def test_password_change_localizes_mismatch_and_weak_password_errors(self):
        self.assertEqual(
            ProfilePasswordChangeForm.error_messages["password_incorrect"],
            "Kata sandi saat ini tidak benar. Coba lagi.",
        )
        mismatch_form = ProfilePasswordChangeForm(
            user=self.user,
            data={
                "old_password": "PastiAman123!",
                "new_password1": "PastiAmanBaru123!",
                "new_password2": "PastiAmanLain123!",
            },
        )
        weak_form = ProfilePasswordChangeForm(
            user=self.user,
            data={
                "old_password": "PastiAman123!",
                "new_password1": "1234567",
                "new_password2": "1234567",
            },
        )

        self.assertFalse(mismatch_form.is_valid())
        self.assertIn(
            "Konfirmasi kata sandi tidak cocok.",
            mismatch_form.errors["new_password2"],
        )
        self.assertFalse(weak_form.is_valid())
        self.assertIn(
            "Kata sandi minimal terdiri dari 8 karakter.",
            weak_form.errors["new_password2"],
        )
        self.assertIn(
            "Kata sandi tidak boleh hanya berisi angka.",
            weak_form.errors["new_password2"],
        )

    def test_profile_edit_saves_user_and_profile_fields(self):
        self.client.force_login(self.user)

        response = self.client.post(self.edit_url, {
            "first_name": "Rani Putri Baru",
            "username": "raniputri",
            "email": "spoofed@example.com",
            "domicile": "Bogor, Jawa Barat",
            "whatsapp": "+62 812 3456 7890",
            "instagram": "@raniputri",
            "facebook": "rani.putri",
        })

        self.assertRedirects(response, self.profile_url)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Rani Putri Baru")
        self.assertEqual(self.user.username, "raniputri")
        self.assertEqual(self.user.email, "rani@example.com")
        self.assertEqual(self.user.profile.domicile, "Bogor, Jawa Barat")
        self.assertEqual(self.user.profile.whatsapp, "+62 812 3456 7890")
        self.assertEqual(self.user.profile.instagram, "@raniputri")
        self.assertEqual(self.user.profile.facebook, "rani.putri")

    def test_profile_edit_rejects_duplicate_username_without_saving_profile(self):
        other_user = User.objects.create_user(username="taken")
        self.client.force_login(self.user)

        response = self.client.post(self.edit_url, {
            "first_name": "Rani Putri Baru",
            "username": other_user.username,
            "domicile": "Jakarta",
            "whatsapp": "",
            "instagram": "",
            "facebook": "",
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Nama pengguna ini sudah digunakan.")
        self.assertFalse(Profile.objects.filter(user=self.user).exists())

    def test_profile_edit_rejects_invalid_image(self):
        self.client.force_login(self.user)

        response = self.client.post(self.edit_url, {
            "first_name": "Rani Putri",
            "username": self.user.username,
            "domicile": "",
            "whatsapp": "",
            "instagram": "",
            "facebook": "",
            "photo": SimpleUploadedFile(
                "avatar.png", b"not an image", content_type="image/png"
            ),
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("photo", response.context["profile_form"].errors)
        self.assertFalse(Profile.objects.filter(user=self.user).exists())

    def test_profile_edit_validates_both_forms_and_keeps_sidebar_values(self):
        self.client.force_login(self.user)

        response = self.client.post(self.edit_url, {
            "first_name": "",
            "username": self.user.username,
            "email": "spoofed@example.com",
            "domicile": "Tidak disimpan",
            "photo": SimpleUploadedFile(
                "avatar.png", b"not an image", content_type="image/png"
            ),
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("first_name", response.context["user_form"].errors)
        self.assertIn("photo", response.context["profile_form"].errors)
        self.assertEqual(response.context["display_name"], "Rani Putri")
        self.assertEqual(response.context["profile"].domicile, "")
        self.assertContains(response, 'aria-label="Menu akun Rani Putri"')
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Rani Putri")
        self.assertEqual(self.user.email, "rani@example.com")
        self.assertFalse(Profile.objects.filter(user=self.user).exists())

    def test_profile_edit_rejects_oversized_photo(self):
        image_data = BytesIO()
        Image.new("RGB", (2, 2), color="green").save(image_data, format="PNG")
        upload = SimpleUploadedFile(
            "large.png", image_data.getvalue(), content_type="image/png"
        )
        self.client.force_login(self.user)

        with patch.object(
            UploadedFile,
            "size",
            new_callable=PropertyMock,
            return_value=4 * 1024 * 1024 + 1,
        ):
            response = self.client.post(self.edit_url, {
                "first_name": "Rani Putri",
                "username": self.user.username,
                "domicile": "",
                "whatsapp": "",
                "instagram": "",
                "facebook": "",
                "photo": upload,
            })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ukuran foto maksimal 4 MB.")

    def test_profile_edit_existing_photo_does_not_read_file_size(self):
        self.client.force_login(self.user)
        profile = Profile.objects.create(
            user=self.user,
            photo="profiles/missing.png",
            domicile="Bogor",
        )

        with override_settings(
            STORAGES={
                "default": {
                    "BACKEND": "django.core.files.storage.FileSystemStorage",
                },
                "staticfiles": {
                    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
                },
            }
        ):
            with patch(
                "django.core.files.storage.FileSystemStorage.size",
                side_effect=OSError("HeadObject should not be called"),
            ):
                response = self.client.post(self.edit_url, {
                    "first_name": "Rani Putri Diperbarui",
                    "username": self.user.username,
                    "domicile": "Depok",
                    "whatsapp": "",
                    "instagram": "",
                    "facebook": "",
                })

        self.assertRedirects(response, self.profile_url)
        profile.refresh_from_db()
        self.assertEqual(profile.photo.name, "profiles/missing.png")
        self.assertEqual(profile.domicile, "Depok")

    def test_profile_edit_uploads_valid_image_to_configured_storage(self):
        image_data = BytesIO()
        Image.new("RGB", (2, 2), color="blue").save(image_data, format="PNG")
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(
                MEDIA_ROOT=media_root,
                STORAGES={
                    "default": {
                        "BACKEND": "django.core.files.storage.FileSystemStorage",
                    },
                    "staticfiles": {
                        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
                    },
                },
            ):
                response = self.client.post(self.edit_url, {
                    "first_name": "Rani Putri",
                    "username": self.user.username,
                    "domicile": "",
                    "whatsapp": "",
                    "instagram": "",
                    "facebook": "",
                    "photo": SimpleUploadedFile(
                        "avatar.png", image_data.getvalue(), content_type="image/png"
                    ),
                })

                self.assertRedirects(response, self.profile_url)
                profile = Profile.objects.get(user=self.user)
                self.assertTrue(profile.photo.name.startswith("profiles/"))
                self.assertTrue(profile.photo.storage.exists(profile.photo.name))

    def test_profile_settings_requires_login(self):
        settings_url = reverse("accounts:profile-settings")
        response = self.client.get(settings_url)

        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?next={settings_url}",
            fetch_redirect_response=False,
        )

    def test_profile_settings_renders_notification_and_password_controls(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("accounts:profile-settings"))

        self.assertTemplateUsed(response, "accounts/profile_settings.html")
        self.assertContains(response, "Undangan transaksi")
        self.assertContains(response, "Keamanan akun")
        self.assertContains(response, "Kata sandi saat ini")
        self.assertContains(response, reverse("accounts:profile"))

    def test_profile_settings_persists_notification_preferences(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("accounts:profile-settings"),
            {
                "action": "notifications",
                "notify_condition_changes": "on",
                "notify_new_login": "on",
            },
        )

        self.assertRedirects(response, reverse("accounts:profile-settings"))
        self.user.refresh_from_db()
        self.assertFalse(self.user.profile.notify_transaction_invites)
        self.assertTrue(self.user.profile.notify_condition_changes)
        self.assertFalse(self.user.profile.notify_transaction_status)
        self.assertTrue(self.user.profile.notify_new_login)

    def test_profile_settings_changes_password_and_keeps_session(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("accounts:profile-settings"),
            {
                "action": "password",
                "old_password": "PastiAman123!",
                "new_password1": "PastiAmanBaru123!",
                "new_password2": "PastiAmanBaru123!",
            },
        )

        self.assertRedirects(response, reverse("accounts:profile-settings"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("PastiAmanBaru123!"))
        self.assertIn("_auth_user_id", self.client.session)
        self.assertFalse(Profile.objects.filter(user=self.user).exists())

    def test_profile_settings_rejects_wrong_current_password(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("accounts:profile-settings"),
            {
                "action": "password",
                "old_password": "salah",
                "new_password1": "PastiAmanBaru123!",
                "new_password2": "PastiAmanBaru123!",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kata sandi saat ini tidak benar")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("PastiAman123!"))
        self.assertFalse(Profile.objects.filter(user=self.user).exists())

    def test_homepage_account_menu_links_to_profile_and_settings(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("homepage"))

        self.assertContains(response, reverse("accounts:profile"))
        self.assertContains(response, reverse("accounts:profile-settings"))
        self.assertContains(response, "Menu akun Rani Putri")

    def test_account_pages_link_back_to_homepage_without_marking_it_active(self):
        self.client.force_login(self.user)

        for url in (self.profile_url, self.edit_url, reverse("accounts:profile-settings")):
            with self.subTest(url=url):
                response = self.client.get(url)
                main_nav = response.content.decode().split(
                    '<nav aria-label="Utama"', maxsplit=1
                )[1].split("</nav>", maxsplit=1)[0]
                self.assertIn('href="/beranda/"', main_nav)
                self.assertNotIn('aria-current="page"', main_nav)


@override_settings(MAILERS={
    "default": {
        "BACKEND": "django.core.mail.backends.locmem.EmailBackend",
        "OPTIONS": {},
    },
})
class LoginLogoutViewTests(TestCase):
    def setUp(self):
        self.login_url = reverse("accounts:login")
        self.logout_url = reverse("accounts:logout")
        self.homepage_url = reverse("homepage")
        self.landing_url = reverse("landing")
        self.password = "PastiAman123!"
        self.user = User.objects.create_user(
            username="alfan",
            email="alfan@example.com",
            password=self.password,
        )

    def test_login_page_renders_for_anonymous_user(self):
        response = self.client.get(self.login_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "accounts/login.html")

    def test_login_succeeds_case_insensitive_email_and_browser_session(self):
        response = self.client.post(
            self.login_url,
            {"email": "ALFAN@Example.com", "password": self.password},
        )

        self.assertRedirects(
            response, self.homepage_url, fetch_redirect_response=False
        )
        self.assertIn("_auth_user_id", self.client.session)
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_successful_login_sends_notification_when_enabled_by_default(self):
        response = self.client.post(
            self.login_url,
            {"email": self.user.email, "password": self.password},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertIn("login berhasil", mail.outbox[0].body)

    def test_successful_login_respects_disabled_notification_preference(self):
        Profile.objects.create(user=self.user, notify_new_login=False)

        response = self.client.post(
            self.login_url,
            {"email": self.user.email, "password": self.password},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 0)

    def test_login_notification_logs_smtp_failure_without_blocking_login(self):
        with patch(
            "apps.accounts.services.EmailMessage.send",
            side_effect=smtplib.SMTPException("SMTP unavailable"),
        ):
            with self.assertLogs("apps.accounts.services", level="WARNING") as logs:
                response = self.client.post(
                    self.login_url,
                    {"email": self.user.email, "password": self.password},
                )

        self.assertEqual(response.status_code, 302)
        self.assertIn("SMTPException", logs.output[0])

    def test_login_notification_logs_os_error_without_blocking_login(self):
        with patch(
            "apps.accounts.services.EmailMessage.send",
            side_effect=OSError("SMTP unavailable"),
        ):
            with self.assertLogs("apps.accounts.services", level="WARNING") as logs:
                response = self.client.post(
                    self.login_url,
                    {"email": self.user.email, "password": self.password},
                )

        self.assertEqual(response.status_code, 302)
        self.assertIn("OSError", logs.output[0])

    def test_protected_link_returns_to_original_query_after_login_retry(self):
        destination = "/undangan/42/?tab=detail&lang=id"
        request = RequestFactory().get(destination)
        request.user = AnonymousUser()
        response = login_required(lambda request: self.fail())(request)
        self.assertEqual(response.url.split("?")[0], self.login_url)

        failed = self.client.post(
            response.url, {"email": self.user.email, "password": "wrong"}
        )
        self.assertContains(failed, "Email atau kata sandi yang kamu masukkan salah.")
        success = self.client.post(
            response.url, {"email": self.user.email, "password": self.password}
        )
        self.assertRedirects(success, destination, fetch_redirect_response=False)

    def test_login_falls_back_to_homepage_for_unsafe_next(self):
        for target in (
            "https://external.example/",
            "//external.example/",
            "http://testserver/",
        ):
            with self.subTest(target=target):
                self.client.logout()
                response = self.client.post(
                    self.login_url,
                    {"email": self.user.email, "password": self.password},
                    query_params={"next": target},
                    secure=True,
                )
                self.assertRedirects(
                    response, self.homepage_url, fetch_redirect_response=False
                )

    def test_login_with_remember_me_sets_14_day_session(self):
        response = self.client.post(
            self.login_url,
            {
                "email": self.user.email,
                "password": self.password,
                "remember_me": "on",
            },
        )

        self.assertRedirects(
            response, self.homepage_url, fetch_redirect_response=False
        )
        self.assertFalse(self.client.session.get_expire_at_browser_close())
        self.assertEqual(
            self.client.session.get_expiry_age(), 60 * 60 * 24 * 14
        )

    def test_login_rejects_wrong_password_with_indonesian_error(self):
        response = self.client.post(
            self.login_url,
            {"email": self.user.email, "password": "salah-password"},
        )

        self.assertContains(
            response, "Email atau kata sandi yang kamu masukkan salah."
        )
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_login_empty_fields_show_indonesian_errors(self):
        response = self.client.post(self.login_url, {"email": "", "password": ""})

        self.assertContains(response, "Email wajib diisi.")
        self.assertContains(response, "Kata sandi wajib diisi.")

    def test_authenticated_user_is_redirected_from_login(self):
        self.client.force_login(self.user)
        response = self.client.get(self.login_url)

        self.assertRedirects(
            response, self.homepage_url, fetch_redirect_response=False
        )

    def test_logout_only_happens_on_post(self):
        self.client.force_login(self.user)

        get_response = self.client.get(self.logout_url)
        self.assertRedirects(
            get_response, self.landing_url, fetch_redirect_response=False
        )
        self.assertIn("_auth_user_id", self.client.session)

        post_response = self.client.post(self.logout_url)
        self.assertRedirects(
            post_response, self.landing_url, fetch_redirect_response=False
        )
        self.assertNotIn("_auth_user_id", self.client.session)

class RegisterViewTests(TestCase):
    def setUp(self):
        self.register_url = reverse("accounts:register")
        self.homepage_url = reverse("homepage")
        self.existing_user = User.objects.create_user(
            username="alfan",
            email="alfan@example.com",
            password="PastiAman123!",
        )

    def test_register_page_renders_for_anonymous_user(self):
        response = self.client.get(self.register_url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "accounts/register.html")

    def test_register_creates_user_normalizes_email_and_logs_in(self):
        response = self.client.post(
            self.register_url,
            {
                "full_name": "Alfan Karim",
                "username": "alfanbaru",
                "email": "  Alfan.Baru@Example.com ",
                "password1": "AmanBanget123!",
                "password2": "AmanBanget123!",
            },
        )

        self.assertRedirects(
            response, self.homepage_url, fetch_redirect_response=False
        )
        created_user = User.objects.get(username="alfanbaru")
        self.assertEqual(created_user.first_name, "Alfan Karim")
        self.assertEqual(created_user.email, "alfan.baru@example.com")
        self.assertIn("_auth_user_id", self.client.session)
        stored_messages = [
            str(m) for m in get_messages(response.wsgi_request)
        ]
        self.assertIn("Akun kamu berhasil dibuat.", stored_messages)

    def test_register_rejects_password_matching_full_name(self):
        response = self.client.post(
            self.register_url,
            {
                "full_name": "Dewi Lestari",
                "username": "pembeli42",
                "email": "buyer@example.com",
                "password1": "Dewi Lestari",
                "password2": "Dewi Lestari",
            },
        )

        self.assertContains(response, "Kata sandi terlalu mirip dengan data akunmu.")
        self.assertFalse(User.objects.filter(username="pembeli42").exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_register_rejects_duplicate_email_and_username(self):
        response = self.client.post(
            self.register_url,
            {
                "full_name": "Duplikat",
                "username": "alfan",
                "email": "ALFAN@EXAMPLE.COM",
                "password1": "AmanBanget123!",
                "password2": "AmanBanget123!",
            },
        )

        self.assertContains(response, "Nama pengguna ini sudah digunakan.")
        self.assertContains(response, "Email ini sudah terdaftar.")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_register_rejects_password_mismatch_and_short_password(self):
        mismatch = self.client.post(
            self.register_url,
            {
                "full_name": "User Baru",
                "username": "userbaru1",
                "email": "baru1@example.com",
                "password1": "AmanBanget123!",
                "password2": "BedaBanget123!",
            },
        )
        self.assertContains(mismatch, "Konfirmasi kata sandi tidak cocok.")

        short = self.client.post(
            self.register_url,
            {
                "full_name": "User Baru",
                "username": "userbaru2",
                "email": "baru2@example.com",
                "password1": "abc12",
                "password2": "abc12",
            },
        )
        self.assertContains(short, "Kata sandi minimal terdiri dari 8 karakter.")

    def test_register_empty_fields_show_indonesian_errors(self):
        response = self.client.post(self.register_url, {})

        for message in (
            "Nama lengkap wajib diisi.",
            "Nama pengguna wajib diisi.",
            "Email wajib diisi.",
            "Kata sandi wajib diisi.",
            "Konfirmasi kata sandi wajib diisi.",
        ):
            self.assertContains(response, message)

    def test_authenticated_user_is_redirected_from_register(self):
        self.client.force_login(self.existing_user)
        response = self.client.get(self.register_url)

        self.assertRedirects(
            response, self.homepage_url, fetch_redirect_response=False
        )


class MailerSettingsTests(SimpleTestCase):
    def test_build_default_mailer_strips_smtp_env_vars(self):
        with patch.dict(
            os.environ,
            {
                "EMAIL_BACKEND": "  django.core.mail.backends.smtp.EmailBackend  ",
                "EMAIL_HOST": "  smtp.example.com  ",
                "EMAIL_PORT": " 465 ",
                "EMAIL_TIMEOUT": " 8 ",
                "EMAIL_USE_TLS": " false ",
            },
            clear=False,
        ):
            mailer = project_settings._build_default_mailer()

        self.assertEqual(
            mailer["BACKEND"], "django.core.mail.backends.smtp.EmailBackend"
        )
        self.assertEqual(mailer["OPTIONS"]["host"], "smtp.example.com")
        self.assertEqual(mailer["OPTIONS"]["port"], 465)
        self.assertEqual(mailer["OPTIONS"]["timeout"], 8)
        self.assertFalse(mailer["OPTIONS"]["use_tls"])

    def test_build_default_mailer_falls_back_for_blank_env_vars(self):
        with patch.dict(
            os.environ,
            {
                "EMAIL_BACKEND": "   ",
            },
            clear=False,
        ):
            console_mailer = project_settings._build_default_mailer()

        self.assertEqual(
            console_mailer,
            {
                "BACKEND": "django.core.mail.backends.console.EmailBackend",
                "OPTIONS": {},
            },
        )

        with patch.dict(
            os.environ,
            {
                "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
                "EMAIL_HOST": "   ",
                "EMAIL_PORT": "   ",
                "EMAIL_TIMEOUT": "   ",
                "EMAIL_USE_TLS": "   ",
            },
            clear=False,
        ):
            smtp_mailer = project_settings._build_default_mailer()

        self.assertEqual(smtp_mailer["OPTIONS"]["host"], "localhost")
        self.assertEqual(smtp_mailer["OPTIONS"]["port"], 587)
        self.assertEqual(smtp_mailer["OPTIONS"]["timeout"], 5)
        self.assertTrue(smtp_mailer["OPTIONS"]["use_tls"])
