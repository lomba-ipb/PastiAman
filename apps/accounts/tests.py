from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

User = get_user_model()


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