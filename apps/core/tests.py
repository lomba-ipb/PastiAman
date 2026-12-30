from html.parser import HTMLParser

from django.templatetags.static import static
from django.test import SimpleTestCase, override_settings
from django.urls import reverse


class ImageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.images = {}

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            image = dict(attrs)
            self.images[image.get("src")] = image


class HomepageTests(SimpleTestCase):
    def test_public_homepage(self):
        response = self.client.get(reverse("home"))
        self.assertTemplateUsed(response, "core/home.html")
        self.assertContains(response, 'lang="id"')
        stylesheet = static("css/home-tailwind.css")
        self.assertContains(response, f'href="{stylesheet}"', count=1)
        for section in ("cara-kerja", "contoh-kasus", "tanya-jawab"):
            self.assertContains(response, f'id="{section}"', count=1)
            self.assertContains(response, f'href="#{section}"', count=2)

    def test_gallery_renders_arrow_availability(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, 'aria-label="Sebelumnya" aria-disabled="true"', count=1)
        self.assertContains(response, 'aria-label="Berikutnya" aria-disabled="false"', count=1)

    @override_settings(SUPABASE_URL="")
    def test_below_the_fold_images_have_lazy_responsive_sources(self):
        response = self.client.get(reverse("home"))
        for width in (960, 1536):
            self.assertContains(response, static(f"images/home/sky-{width}.webp"))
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
                small_url = static(f"images/home/{name}-{small}.webp")
                large_url = static(f"images/home/{name}-{large}.webp")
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
    def test_supabase_homepage_photos_include_local_fallbacks(self):
        response = self.client.get(reverse("home"))
        base = "https://dev.example.com/storage/v1/object/public/public-images/home/"
        parser = ImageParser()
        parser.feed(response.content.decode(response.charset))
        for name in ("record", "agree", "arrival", "compare", "sole", "clouds"):
            with self.subTest(image=name):
                small, large = (960, 1920) if name == "clouds" else (480, 960)
                small_file = f"{name}-{small}.webp"
                large_file = f"{name}-{large}.webp"
                local_small = static(f"images/home/{small_file}")
                local_large = static(f"images/home/{large_file}")
                image = parser.images[f"{base}{small_file}"]
                self.assertEqual(image["srcset"], f"{base}{small_file} {small}w, {base}{large_file} {large}w")
                self.assertEqual(image["data-fallback-src"], local_small)
                self.assertEqual(image["data-fallback-srcset"], f"{local_small} {small}w, {local_large} {large}w")

        hero = parser.images[f"{base}sky-960.webp"]
        self.assertEqual(hero["data-fallback-src"], static("images/home/sky-960.webp"))
        self.assertContains(response, f'srcset="{base}sky-1536.webp"')
        self.assertContains(response, f'data-fallback-srcset="{static("images/home/sky-1536.webp")}"')
        self.assertContains(response, static("images/home/logo.svg"))
        self.assertNotContains(response, "private-test-key")
        self.assertNotContains(response, "/object/public/evidence/")
