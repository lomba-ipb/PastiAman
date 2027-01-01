"""Optional offline mobile tests, run explicitly with Django and Playwright."""

import os
from asyncio import Event
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import urlsplit

from asgiref.sync import sync_to_async
from django.contrib.staticfiles.finders import find
from playwright.async_api import async_playwright, expect

from integrations.gemini import GeminiConfigurationError, GeminiUnavailable

from . import services
from .test_agent import ANGLES, SCRATCH, view
from .test_execution_controls import ExecutionControlCase
from .test_quality import DAMAGED_SHOE, INTACT_SHOE


class MobileExecutionTests(ExecutionControlCase):
    async def serve(self, route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc != "testserver":
            return await route.abort()
        if url.path.startswith("/static/"):
            return await route.fulfill(path=find(url.path[8:]))
        if url.path == self.page + "foto/":
            self.covers += 1
            return await route.fulfill(path=DAMAGED_SHOE)
        response = await sync_to_async(self.client.generic)(
            request.method, url.path, request.post_data_buffer or b"",
            content_type=request.headers.get("content-type", ""), HTTP_HX_REQUEST=request.headers.get("hx-request", ""),
        )
        self.requests.append((request.method, response.status_code))
        await route.fulfill(status=response.status_code, body=response.content, content_type=response["Content-Type"])

    @asynccontextmanager
    async def mobile(self):
        self.requests, self.covers = [], 0
        errors = []
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL"))
            page = await browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            page.on("pageerror", errors.append)
            await page.route("**/*", self.serve)
            await page.clock.install()
            await page.goto("http://testserver" + self.page)
            yield page
            self.assertFalse(await page.evaluate("document.documentElement.scrollWidth > innerWidth"))
            self.assertEqual(errors, [])
            await browser.close()

    async def poll(self, page):
        settled = page.locator("#refresh:not(.htmx-settling) #updates")
        previous = await settled.element_handle()
        await page.clock.fast_forward(3100)
        await previous.wait_for_element_state("hidden")
        # A terminal update contains only a screen-reader label and has no visible box.
        await settled.wait_for(state="attached")

    async def test_one_click_six_views_and_one_cover(self):
        await sync_to_async(self.set_views)(ANGLES)
        self.storage.side_effect = [
            (DAMAGED_SHOE if angle == "right" else INTACT_SHOE).read_bytes() for angle in ANGLES
        ]
        self.inspect.side_effect = [view(a, defects=[SCRATCH] if a == "right" else []) for a in ANGLES]
        async with self.mobile() as page:
            await self.poll(page)
            self.assertEqual(self.requests, [("GET", 200)] * 2)
            await page.locator("#advance").click()
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "READY_FOR_REVIEW")
            await expect(page.locator("#events li")).to_have_count(6)
            await expect(page.locator("#totals")).to_contain_text("1 temuan")
            self.assertEqual(self.requests[2:], [("POST", 204), ("GET", 200)] * 6)
            self.assertEqual(self.covers, 1)
            self.assertEqual(await self.Step.objects.acount(), 6)

    async def test_retry_only_after_server_deadline(self):
        self.inspect.side_effect = [GeminiUnavailable("busy", 90), view("right")]
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            self.now += timedelta(seconds=89)
            await self.poll(page)
            self.assertEqual(self.inspect.call_count, 1)
            self.now += timedelta(seconds=1)
            await self.poll(page)
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "NEEDS_EVIDENCE")
            self.assertEqual(self.inspect.call_count, 2)
            await expect(page.locator("#events li")).to_have_count(2)

    async def test_lease_race_resumes_same_photo_once_after_expiry(self):
        self.inspect.side_effect = GeminiConfigurationError("private")
        async with self.mobile() as page:
            await sync_to_async(services.acquire_presell_lease)(self.run, self.initial, now=self.now)
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            self.storage.assert_not_called()
            self.now += timedelta(seconds=60)
            await self.poll(page)
            await expect(page.locator("#guidance")).to_have_attribute("data-action", "FAILED")
            await expect(page.locator("#refresh [hx-get], #advance")).to_have_count(0)
            self.assertEqual(self.inspect.call_count, 1)

    async def test_reload_during_wait_requires_new_click(self):
        self.inspect.side_effect = [GeminiUnavailable("busy", 30), view("right", "POSSIBLE_BLUR")]
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            await page.reload()
            self.now += timedelta(seconds=30)
            await self.poll(page)
            await expect(page.locator("#advance")).to_have_text("Coba lagi")
            await self.poll(page)
            self.assertEqual(self.inspect.call_count, 1)
            await page.locator("#advance").click()
            await expect(page.locator("#totals")).to_contain_text("1 foto ulang")
            await expect(page.locator("#events")).to_contain_text("buram")

    async def test_no_immediate_repeat_when_post_does_not_advance(self):
        posts = []

        async def no_work(route):
            posts.append(route.request.method)
            await route.fulfill(status=204)

        async with self.mobile() as page:
            await page.route("**/lanjut/", no_work)
            async with page.expect_response("**/progres/"):
                await page.locator("#advance").click()
            await expect(page.locator("#advance")).to_be_enabled()
            await self.poll(page)
            self.assertEqual(posts, ["POST"])

    async def test_slow_post_blocks_polling_and_error_recovery_only_reads(self):
        release = Event()

        async def unavailable(route):
            await release.wait()
            await route.fulfill(status=503)

        async with self.mobile() as page:
            await page.route("**/lanjut/", unavailable)
            async with page.expect_request("**/lanjut/"):
                await page.locator("#advance").click()
            try:
                await page.clock.fast_forward(3100)
                await expect(page.locator("#advance")).to_be_disabled()
                await expect(page.locator("#guidance")).to_contain_text("tetap buka", timeout=1000)
                self.assertEqual(self.requests, [("GET", 200)])
            finally:
                release.set()
            await expect(page.locator("#guidance")).to_contain_text("Muat ulang hasil")
            await page.locator("#refresh [hx-get]").click()
            await expect(page.locator("#advance")).to_be_enabled()
            await self.poll(page)
            await expect(page.locator("#advance")).to_be_enabled()

    async def test_revocation_cancels_automatic_retry_even_if_permission_returns(self):
        self.inspect.side_effect = GeminiUnavailable("busy", 30)
        async with self.mobile() as page:
            await page.locator("#advance").click()
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "WAIT")
            self.eligible = False
            await self.poll(page)
            await expect(page.locator("#updates")).to_have_attribute("data-execution", "STOP")
            self.eligible = True
            self.now += timedelta(seconds=30)
            await self.poll(page)
            await self.poll(page)
            await expect(page.locator("#advance")).to_be_enabled()
            self.assertEqual(self.inspect.call_count, 1)
