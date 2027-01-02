from html.parser import HTMLParser
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.templatetags.static import static
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse


class ImageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = {}

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            image = dict(attrs)
            self.images[image.get("src")] = image


class LandingPageTests(SimpleTestCase):
    def test_public_landing_page(self):
        response = self.client.get(reverse("landing"))
        self.assertTemplateUsed(response, "core/landing/index.html")
        self.assertContains(response, 'lang="id"')
        stylesheet = static("css/landing-tailwind.css")
        self.assertContains(response, f'href="{stylesheet}"', count=1)
        for section in ("cara-kerja", "contoh-kasus", "tanya-jawab"):
            self.assertContains(response, f'id="{section}"', count=1)
            self.assertContains(response, f'href="#{section}"', count=2)

    def test_gallery_renders_arrow_availability(self):
        response = self.client.get(reverse("landing"))
        self.assertContains(response, 'aria-label="Sebelumnya" aria-disabled="true"', count=1)
        self.assertContains(response, 'aria-label="Berikutnya" aria-disabled="false"', count=1)

    @override_settings(SUPABASE_URL="")
    def test_below_the_fold_images_have_lazy_responsive_sources(self):
        response = self.client.get(reverse("landing"))
        for width in (960, 1536):
            self.assertContains(response, static(f"images/landing/sky-{width}.webp"))
        parser = ImageParser()
        parser.feed(response.content.decode(response.charset))

        variants = {
            "record": (480, 960),
            "agree": (480, 960),
            "arrival": (480, 960),
            "compare": (480, 960),
            "sole": (480, 960),
            "clouds": (960, 1920),
        }
        for name, (small, large) in variants.items():
            with self.subTest(image=name):
                small_url = static(f"images/landing/{name}-{small}.webp")
                large_url = static(f"images/landing/{name}-{large}.webp")
                self.assertIn(small_url, parser.images)
                image = parser.images[small_url]
                self.assertEqual(image.get("loading"), "lazy")
                self.assertEqual(
                    image.get("srcset"), f"{small_url} {small}w, {large_url} {large}w"
                )

    @override_settings(
        SUPABASE_URL="https://dev.example.com",
        SUPABASE_ASSETS_BUCKET="public-images",
        SUPABASE_SECRET_KEY="private-test-key",
    )
    def test_supabase_landing_page_photos_include_local_fallbacks(self):
        response = self.client.get(reverse("landing"))
        base = "https://dev.example.com/storage/v1/object/public/public-images/landing/"
        parser = ImageParser()
        parser.feed(response.content.decode(response.charset))
        for name in ("record", "agree", "arrival", "compare", "sole", "clouds"):
            with self.subTest(image=name):
                small, large = (960, 1920) if name == "clouds" else (480, 960)
                small_file = f"{name}-{small}.webp"
                large_file = f"{name}-{large}.webp"
                local_small = static(f"images/landing/{small_file}")
                local_large = static(f"images/landing/{large_file}")
                image = parser.images[f"{base}{small_file}"]
                self.assertEqual(image["srcset"], f"{base}{small_file} {small}w, {base}{large_file} {large}w")
                self.assertEqual(image["data-fallback-src"], local_small)
                self.assertEqual(image["data-fallback-srcset"], f"{local_small} {small}w, {local_large} {large}w")

        hero = parser.images[f"{base}sky-960.webp"]
        self.assertEqual(hero["data-fallback-src"], static("images/landing/sky-960.webp"))
        self.assertContains(response, f'srcset="{base}sky-1536.webp"')
        self.assertContains(response, f'data-fallback-srcset="{static("images/landing/sky-1536.webp")}"')
        logo = static("images/landing/logo.svg")
        self.assertContains(response, f'src="{logo}"', count=2)
        self.assertEqual(parser.images[logo]["alt"], "PastiAman")
        favicon = static("images/landing/monogram.svg")
        self.assertContains(response, f'<link rel="icon" href="{favicon}">', html=True)
        self.assertNotContains(response, "private-test-key")
        self.assertNotContains(response, "/object/public/evidence/")


class HomepageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="member")

    @override_settings(DEBUG=True)
    def test_local_example_homepage_opens_without_login(self):
        landing = self.client.get(reverse("landing"))
        self.assertContains(landing, '<a href="/akun/masuk/">Masuk</a>', html=True)
        response = self.client.get(reverse("homepage"))
        self.assertContains(response, "Rani")
        self.assertContains(response, "Nike Air Force 1")
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    @override_settings(DEBUG=True)
    def test_remote_visitor_cannot_use_local_preview(self):
        remote = {"REMOTE_ADDR": "192.0.2.1"}
        landing = self.client.get(reverse("landing"), **remote)
        self.assertNotContains(landing, 'href="/beranda/"')
        self.assertRedirects(self.client.get(reverse("homepage"), **remote), reverse("landing"))

    @override_settings(DEBUG=False)
    def test_anonymous_users_return_to_landing(self):
        self.assertNotContains(self.client.get(reverse("landing")), 'href="/beranda/"')
        self.assertRedirects(self.client.get(reverse("homepage")), reverse("landing"))

    def test_member_gets_homepage_with_account_name_and_placeholder_transactions(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("homepage"))
        self.assertTemplateUsed(response, "core/homepage/index.html")
        self.assertContains(response, 'lang="id"')
        self.assertContains(response, 'aria-current="page"')
        self.assertContains(response, "member")
        self.assertContains(response, static("css/homepage-tailwind.css"))
        self.assertNotContains(response, "landing-tailwind.css")

    def test_greeting_and_footer_shortcuts(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("homepage"))
        for text in ("Halo,", "Buat Undangan", "Buka undangan", "Lihat di GitHub"):
            self.assertContains(response, text)
        self.assertContains(response, 'id="mulai-transaksi"')
        self.assertContains(response, 'href="#mulai-transaksi"')

    @override_settings(DEBUG=True)
    def test_example_transactions(self):
        response = self.client.get(reverse("homepage"))
        self.assertContains(response, 'href="#transaksi"')
        self.assertContains(response, 'data-role="seller"', count=2)
        self.assertContains(response, 'data-role="buyer"', count=1)
        for text in (
            "Nike Air Force 1", "Rp650.000", "Menunggu pembeli",
            "Fujifilm X-T30", "Rp8.500.000", "Dalam pengiriman",
            "Kemeja Oxford Biru", "Rp175.000", "Draf pribadi",
        ):
            self.assertContains(response, text, count=1)

    def test_empty_transactions(self):
        self.client.force_login(self.user)
        with patch("apps.core.views.EXAMPLE_TRANSACTIONS", ()):
            response = self.client.get(reverse("homepage"))
        self.assertContains(response, "Belum ada transaksi.")
        self.assertNotContains(response, "data-role=")

    def test_role_filters_reflect_available_transactions(self):
        from apps.deals.models import DealRole
        from apps.deals.services import create_deal

        create_deal(actor=self.user, creator_role=DealRole.SELLER, item_name="Barang 1")
        create_deal(actor=self.user, creator_role=DealRole.SELLER, item_name="Barang 2")
        create_deal(actor=self.user, creator_role=DealRole.BUYER, item_name="Barang 3")

        self.client.force_login(self.user)
        response = self.client.get(reverse("homepage"))
        self.assertEqual(response.context["filters"], [
            ("all", "Semua", 3), ("seller", "Penjual", 2), ("buyer", "Pembeli", 1),
        ])
        self.assertContains(response, 'aria-pressed="true"', count=1)
        self.assertContains(response, 'aria-pressed="false"', count=2)
        self.assertContains(response, static("js/homepage.js"))

    def test_phone_actions_and_navigation(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("homepage"))
        for text in ("Catat kondisi", "Minta detail", "Kembali ke atas"):
            self.assertContains(response, text)
        self.assertContains(response, f'href="{reverse("deals:create")}?role=buyer"')
        self.assertContains(response, 'href="#top"')

    def test_user_transactions_avoid_n_plus_one_and_hardcoded_shoes_image(self):
        from apps.deals.models import DealRole
        from apps.deals.services import create_deal, create_revision

        deal1, _ = create_deal(
            actor=self.user, creator_role=DealRole.SELLER, item_name="Kamera v1"
        )
        create_revision(deal=deal1, actor=self.user, item_name="Kamera v2")
        for idx in range(3):
            create_deal(
                actor=self.user,
                creator_role=DealRole.SELLER,
                item_name=f"Jaket {idx}",
            )

        self.client.force_login(self.user)
        with self.assertNumQueries(5):
            response = self.client.get(reverse("homepage"))

        self.assertContains(response, "Kamera v2")
        self.assertNotContains(response, "shoes.webp")
